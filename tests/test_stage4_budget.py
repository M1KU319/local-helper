"""No live inference. Measure whole requests, page turns, actual dispatch and stored results."""
import json
import os
from pathlib import Path

import pytest

from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan, uid
from test_secretary_memory import ask
from test_stage4_retrieval import small
from local_helper.secretary import reminders as reminder_ops
from local_helper import inference, runtime
from local_helper.contracts import Plan, Reply, Result
from local_helper.secretary import AUDIT_CORRECT, kernel, ledger


def read(**args):
    return {"read": {"resource":"reminders", **args}, "actions":[], "question":None}


def rename(item, text):
    return plan(dict(tool="rename", target=item["id"], version=item["version"], text=text)).model_dump()


def record(h, conv):
    with h.env.pool.connection() as conn:
        return ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]


@pytest.mark.parametrize("trial", ["metered", "fallback"])
def test_request_budget_includes_system_schema_history_feedback_and_output(trial):
    counts, calls, writes = [], [], []

    class Model:
        def count_tokens(self, request):
            counts.append(request)
            assert request.system and request.schema["properties"]["actions"]
            assert "历史资料" in request.prompt
            if trial == "metered":
                return 100 if len(counts) == 1 else 101

        def infer(self, request, abort=None):
            calls.append(request)
            return Reply(plan().model_dump())

    p = inference.profile(None).model_copy(update={"token_limits":{"actions":2148}})
    trace = []
    def failed(decision):
        writes.append(decision)
        return Result("invalid_version", {"version":3}, True)
    result = runtime.configured(Model(), None, p).run("actions", {"history":["历史资料"]}, Plan, failed, trace)
    info = result.evidence
    assert info["reserve"] == 2048 and info["token_limit"] == 2148
    assert info["input_tokens"] + info["reserve"] > info["token_limit"]
    assert info["schema_chars"] > 0 and info["system_chars"] == len(counts[-1].system)
    assert result.code == "context_limit" and trace[-1]["raw"] is None
    if trial == "metered":
        assert info["meter"] == "adapter" and info["input_tokens"] == 101
        assert len(calls) == len(writes) == 1 and "invalid_version" in counts[-1].prompt
    else:
        assert info["meter"] == "utf8_estimate" and not calls and not writes


def test_excess_page_is_recoverable_without_authorizing_the_other_targets(lh):
    c = lh.client()
    effects = commit(lh, small(lh, c.device_id), plan(*(create("同一系列"+str(i)) for i in range(15)))).evidence["effects"]
    wanted = effects[7]["id"]
    step = []
    def decide(prompt):
        turn = json.loads(prompt.splitlines()[-1])
        step.append(turn)
        if len(step) == 1:
            return read(limit=15)
        if len(step) == 2:
            assert turn["attempts"][-1]["result"]["code"] == "page_too_large"
            assert "page" not in turn["input"]
            return read(ids=[wanted], limit=1)
        return rename(turn["input"]["page"]["items"][0], "已核对")
    from test_stage4_retrieval import policy
    policy(lh, context_mode="catalog", page_chars=1024)
    lh.local.plan = decide
    conv, _ = ask(lh, c, "核对所选对象")
    audit = record(lh, conv)
    assert [x["result"]["code"] for x in audit["found"]] == ["page_too_large","read","ok"]
    assert audit["observed"] == [wanted] and head(lh, wanted)["payload"]["text"] == "已核对"


def test_mixed_query_and_action_or_unbounded_reads_cannot_write(lh):
    from test_stage4_retrieval import policy
    c = lh.client()
    policy(lh, read_steps=2)
    lh.local.plan = {**read(), "actions":[create()]}
    conv, _ = ask(lh, c, "签名一")
    assert record(lh, conv)["result"]["code"] == "separate_read_and_write"
    lh.local.plan = read()
    conv, _ = ask(lh, c, "签名二")
    a = record(lh, conv)
    assert a["result"]["code"] == "read_limit" and len(a["found"]) == 3
    assert not lh.scalar("SELECT count(*) FROM chat_reminders")


def test_default_signed_paged_budget(lh, monkeypatch):
    """Target by actual position, not by ID. Historical data alone must not grant a current write."""
    c = lh.client()
    device = c.device_id
    sizes, ids, calls = [], [], []
    dispatch = reminder_ops.change
    def measure(a, *args):
        calls.append(a.target)
        return dispatch(a, *args)
    monkeypatch.setattr(reminder_ops, "change", measure)
    for count in (1, 200, 300, 640):
        for first in range(len(ids),count,100):
            result = commit(lh, small(lh, device), plan(*(create(f"合成日程第{i:04d}项")
                                                          for i in range(first, min(count,first+100)))))
            ids.extend(x["id"] for x in result.evidence["effects"])
        assert len(ids) == count
        for pos in sorted({0,count//2,count-1}):
            target, before, chosen = ids[pos], head(lh, ids[pos]), []
            title = f"核对第{pos+1}项，共{count}项"
            calls.clear()
            def find(prompt):
                data = json.loads(prompt.splitlines()[-1])["input"]
                assert data["catalog"]["reminders"] == count
                if data["reminders"]:
                    assert count == 1
                    return rename(data["reminders"][pos], title)
                page = data.get("page")
                if page:
                    chosen.extend(page["items"])
                    if len(chosen) > pos:
                        return rename(chosen[pos], title)
                    assert page["next"] is not None
                return read(limit=55, order="created", direction="desc" if pos == count-1 else "asc",
                            cursor=page["next"] if page else None)

            def by_position(prompt):
                if pos != count - 1 or count == 1:
                    return find(prompt)
                view = json.loads(prompt.splitlines()[-1])["input"]
                if "page" in view:
                    return rename(view["page"]["items"][0], title)
                return read(limit=1, order="created", direction="desc")

            lh.local.plan = by_position
            request = f"核对排序位置 {pos+1}"
            conv, end = ask(lh, c, request)
            a, result = record(lh, conv), head(lh, target)
            assert calls == [target] and result["seq"] > before["seq"] and result["payload"]["text"] == title
            assert a["result"]["code"] == "ok" and a["outcome"]["effects"][0]["id"] == target
            events = a["found"]
            assert events[-1]["raw"]["actions"][0]["target"] == target
            assert all(e["usage"]["budget"]["size"] <= 48000 for e in events)
            assert len(events) > 1 or count == 1
            assert end["end"]["type"] == "done"
            sizes.append(dict(count=count, position=pos+1, model_calls=len(events), reads=len(events)-1,
                              dispatch=len(calls), stored=True, hit=True, result=a["result"]["code"],
                              inputs=[e["usage"]["budget"] for e in events]))
    target = ids[0]
    step = []
    def from_history(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        step.append(view)
        if len(step) == 1:
            return read(versions=True, status="all", contains="合成日程第0000项")
        if len(step) == 2:
            row, = view["page"]["items"]
            assert not row["current"]
            return read(ids=[row["id"]])
        return rename(view["page"]["items"][0], "已核对历史")
    calls.clear()
    lh.local.plan = from_history
    conv, _ = ask(lh, c, "核对原来那一项")
    assert calls == [target] and head(lh, target)["payload"]["text"] == "已核对历史"
    audit = record(lh, conv)
    assert len(step) == 3 and audit["result"]["code"] == "ok"
    sizes.append(dict(count=count, position="history", model_calls=len(step), reads=2, dispatch=len(calls),
                      stored=True, hit=True, result="ok", inputs=[e["usage"]["budget"] for e in audit["found"]]))
    if dest := os.environ.get("LH_CATALOG_REPORT"):
        Path(dest).write_text(json.dumps(sizes, indent=2)+"\n")
