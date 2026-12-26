"""Read-only explanation choices via a signed turn and a synthetic local model."""
import json

import pytest
from test_secretary import WHICH, lh, revoke, uid
from test_secretary_again import put
from test_secretary_why import given
from test_stage4_retrieval import policy

from local_helper.secretary import REMINDER, ledger, why, wire
from local_helper.secretary.client import follow


def submit(h, client, answer, question="照明演示为什么排在傍晚？"):
    conv = uid()
    h.local.answers[WHICH] = answer
    h.cloud.answers.append(["模拟回答"])
    reply = follow(client.send(conv, uid(), question))
    with h.env.pool.connection() as conn:
        row = ledger.turn_head(conn, conv, 1)
    return reply, row and row["payload"]


def test_why_agent_can_read_past_the_first_page(lh, env):
    c = lh.client()
    target, _ = put(lh, env, "布置荧光板")
    for label in ("裁切", "收纳", "照明演示"):
        put(lh, env, label)
    policy(lh, why_candidates=2)
    pages = []

    def decide(prompt):
        page = given(prompt)
        pages.append(page)
        selected = [n for n, text in page.items() if "布置荧光板" in text]
        return {"is": why.ONE if selected else "下一页", "n": selected}

    reply, record = submit(lh, c, decide)
    assert reply["end"]["type"] == "done", reply["end"]
    assert [list(page) for page in pages] == [[1, 2], [3, 4]]
    assert not any("布置荧光板" in text for text in pages[0].values())
    assert record["why_of"] == {"is": why.ONE, "of": [{"kind": REMINDER, "id": target}]}
    assert record["displayed"] == [target] and "布置荧光板" in reply["text"]
    assert "照明演示" not in reply["text"] and not lh.cloud.bodies
    assert [p["count"] for p in record["why_pages"]] == [2, 2]
    assert [p["raw"]["is"] for p in record["why_pages"]] == ["下一页", why.ONE]
    assert len(record["usage"]["why"]) == 2
    assert "收纳" not in json.dumps(record["why_pages"], ensure_ascii=False)


@pytest.mark.parametrize("question", ["孤舟绳结怎么回事", "装箱标签怎么回事", "What happened?"])
def test_why_directory_ignores_question_overlap_and_stops_on_none(lh, env, question):
    c = lh.client()
    put(lh, env, "孤舟绳结")
    put(lh, env, "装箱标签")
    policy(lh, why_candidates=1)
    pages = []

    def decline(prompt):
        pages.append(given(prompt))
        return {"is": why.NONE, "n": []}

    reply, record = submit(lh, c, decline, question)
    assert reply["end"]["type"] == "done" and not record["why"]
    assert record["why_of"] == {"is": why.NONE, "of": []}
    assert len(pages) == 1 and "装箱标签" in pages[0][1] and len(lh.cloud.bodies) == 1
    assert record["why_pages"][0]["count"] == 1 and not record.get("stay")


@pytest.mark.parametrize("failure", ["revoked", "not_shown", "limit", "mixed"])
def test_why_cannot_read_after_revocation_or_invent_an_index(lh, env, failure):
    c = lh.client()
    put(lh, env, "未展示的旧项目")
    put(lh, env, "首项")
    policy(lh, why_candidates=1, read_steps=0 if failure == "limit" else 1)
    pages = []

    def choose(prompt):
        pages.append(given(prompt))
        if failure == "revoked":
            revoke(env, c.device_id)
        if failure == "not_shown":
            return {"is": why.ONE, "n": [2]}
        return {"is": "下一页", "n": [1] if failure == "mixed" else []}

    if failure == "revoked":
        with pytest.raises(wire.Incomplete):
            submit(lh, c, choose)
    else:
        result, _ = submit(lh, c, choose)
        assert result["end"]["type"] == "error"
        assert "未展示的旧项目" not in result["text"]
    assert len(pages) == 1 and "首项" in pages[0][1] and not lh.cloud.bodies


def test_why_selected_errand_retains_all_decisions_in_ledger_order(lh, env):
    from test_consent_sources import step
    from local_helper.secretary import decisions

    c = lh.client()
    task = step(env, "核对参展信息")
    cell = dict(exact=False, site="forms.test", title="申请表", asked=None, agreed=None, do="fill", kind=None)
    items = []
    for i in range(11):
        key = f"{task}/t{i}"
        items.append(decisions.record(
            decisions.FILL, f"填写展台{i}号", decisions.SELF, f"依据编号{i}号", by=decisions.MODEL,
            conversation_id=None, errand={"id": task, "step": key}, refs=[{"kind": "errand.step", "id": key}],
            detail=dict(cell, on=f"展台{i}号", cell=f"c{i}")))
    lh.app.write(items, since=None)

    def select(prompt):
        return {"is": why.ONE, "n": [n for n, text in given(prompt).items() if "替他办的「核对参展信息」" in text]}

    reply, record = submit(lh, c, select, "为何填写展台10号")
    assert reply["end"]["type"] == "done" and not lh.cloud.bodies
    assert record["why_of"]["of"][0]["id"] == task
    text = record["local_materials"]
    order = [text.index(f"依据编号{i}号") for i in range(11)]
    assert order == sorted(order)
    assert len({r["seq"] for r in record["found"] if r["n"] in record["why"]}) == len(items)


def test_erasure_between_why_pages_stops_delivery(lh, env):
    from local_helper import erase
    from test_agent_kernel import create, plan

    c, first = lh.client(), uid()
    lh.local.plan = plan(create("橄榄色图册")).model_dump()
    assert follow(c.send(first, uid(), "提醒我收好图册"))["end"]["type"] == "done"
    lh.local.plan = plan().model_dump()
    put(lh, env, "剪纸")
    policy(lh, why_candidates=1)
    pages = []

    def remove(prompt):
        pages.append(given(prompt))
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=first), by="测试", screenpipe=None)
        return {"is": "下一页", "n": []}

    result, _ = submit(lh, c, remove)
    assert len(pages) == 1 and "剪纸" in pages[0][1] and not lh.cloud.bodies
    assert result["end"]["type"] == "error" and result["end"]["error"] != "internal"
    assert "橄榄色图册" not in result["text"]


def test_why_budget_rejection_never_dispatches(lh, env):
    from local_helper import runtime

    c = lh.client()
    put(lh, env, "不应展示")
    a = lh.app.assistant
    profile = a.agent.profile.model_copy(update={"context_limits": {"why": 1}})
    lh.app._assistant = runtime.configured(a.agent.model, a.name, profile, health=a.health)
    result, _ = submit(lh, c, {"is": why.NONE, "n": []})
    assert result["end"]["type"] == "error" and "context_limit" in result["end"]["detail"]
    assert not lh.local.asked(WHICH) and not lh.cloud.bodies
