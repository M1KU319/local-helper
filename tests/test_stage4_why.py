"""Read-only explanation choices via a signed turn and a synthetic local model."""
import json

import pytest
from decision_fixture import call, packet, terminal
from test_secretary import WHICH, lh, revoke, uid
from test_secretary_again import put
from test_secretary_why import given
from test_stage4_retrieval import policy

from local_helper.secretary import REMINDER, ledger, why, wire
from local_helper.secretary.client import follow


def submit(h, client, answer, question="照明演示为什么排在傍晚？"):
    conv = uid()
    def choose(prompt):
        view = packet(prompt)["input"]
        if not view["steps"]:
            assert "history.explain" in view["tools"]
            return call("history.explain", {})
        step, = view["steps"]
        assert step["name"] == "history.explain" and step["code"] == "ok"
        return terminal()

    h.local.decision = choose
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


QUESTION = "我说的核对事项进展如何"
BUDGET = 1450


def budget(lh, limit=BUDGET, *, steps=12):
    from local_helper import runtime

    a = lh.app.assistant
    profile = a.agent.profile.model_copy(update={
        "context_limits": {**a.agent.profile.context_limits, "why": limit},
        "why_candidates": 24, "read_steps": steps,
    })
    lh.app._assistant = runtime.configured(a.agent.model, a.name, profile, health=a.health, url=a.url)


def rejected(rec, first, count, limit):
    rows = rec["why_rejected"]
    assert rows and (rows[0]["first"], rows[0]["count"]) == (first, count)
    for row in rows:
        assert row["code"] == "context_limit" and row["stage"] == "why" and row["dispatched"] is False
        assert row["size"] > row["limit"] == limit
        assert row["schema_chars"] > 0 and row["system_chars"] > 0
        assert row["input_tokens"] > 0 and row["reserve"] > 0 and row["token_limit"] > 0 and row["meter"]
    assert "合成档案" not in json.dumps(rows, ensure_ascii=False)


def no_fit(rec, end):
    assert end["type"] == "error" and rec["status"] == "failed"
    assert end["error"] == rec["error_code"] == "context_limit"
    assert not rec.get("why_pages") and not rec["usage"].get("why")
    rejected(rec, 1, 1, 1)
    assert rec["budget_rejection"] == {k: v for k, v in rec["why_rejected"][-1].items()
                                        if k not in ("first", "count")}


def test_why_budget_rejection_never_dispatches(lh, env):
    c = lh.client()
    put(lh, env, "不应展示")
    budget(lh, limit=1)
    result, rec = submit(lh, c, {"is": why.NONE, "n": []})
    assert "context_limit" in result["end"]["detail"]
    assert not lh.local.asked(WHICH) and not lh.cloud.bodies
    no_fit(rec, result["end"])
    assert "不应展示" not in json.dumps(rec["why_rejected"], ensure_ascii=False)


def archives(lh, env):
    labels = [f"合成档案{i}" + "分卷整理交付与单据收纳" * 5 for i in range(24)]
    for label in labels:
        put(lh, env, label)
    return list(reversed(labels))


@pytest.mark.parametrize("next_page", [False, True], ids=["stop", "continue"])
def test_why_delivers_a_fitting_prefix_in_original_order(lh, env, next_page, request):
    client = lh.client()
    expected = archives(lh, env)
    budget(lh)
    pages = []

    def choose(prompt):
        page = given(prompt)
        pages.append(page)
        more = next_page and max(page) < len(expected)
        return {"is": why.NEXT if more else why.NONE, "n": []}

    result, rec = submit(lh, client, choose, QUESTION)
    prompts = lh.local.asked(WHICH)
    request.node.user_properties.append(("why_page_sizes", json.dumps({
        "rows": [len(page) for page in pages], "prompts": list(map(len, prompts)),
    })))
    assert result["end"]["type"] == "done", result["end"]
    assert rec["why_of"] == {"is": why.NONE, "of": []} and not rec["why"]
    assert "模拟回答" in result["text"] and len(lh.cloud.bodies) == 1
    assert 0 < len(pages[0]) < len(expected)
    assert len(prompts) == len(pages) == len(rec["why_pages"])
    rejected(rec, 1, len(expected), BUDGET)
    assert not rec.get("budget_rejection")
    costs = rec["usage"]["why"]
    measured = costs if isinstance(costs, list) else [costs]
    assert [cost["budget"]["size"] for cost in measured] == list(map(len, prompts))
    assert all(cost["budget"]["limit"] == BUDGET for cost in measured)
    assert all(QUESTION in prompt and len(prompt) <= BUDGET for prompt in prompts)
    delivered = [(n, text) for page in pages for n, text in page.items()]
    assert [n for n, text in delivered] == list(range(1, len(delivered) + 1))
    assert all(expected[n - 1][:60] in text for n, text in delivered)
    if next_page:
        assert len(pages) > 1 and len(delivered) == len(expected)
    else:
        assert len(pages) == 1
    for i, (data, page) in enumerate(zip(rec["why_pages"], pages)):
        assert (data["first"], data["count"], data["remaining"]) == (
            min(page), len(page), len(expected) - max(page))
        assert data["raw"] == {"is": why.NONE if i == len(pages) - 1 else why.NEXT, "n": []}
        assert data["chars"] == len("\n".join(f"{n}：{value}" for n, value in page.items()))
    assert "合成档案" not in json.dumps(rec["why_pages"], ensure_ascii=False)


def test_why_smaller_pages_obey_the_read_limit(lh, env):
    c = lh.client()
    archives(lh, env)
    budget(lh, steps=1)
    result, _ = submit(lh, c, {"is": why.NEXT, "n": []}, QUESTION)
    attempts = lh.local.asked(WHICH)
    assert len(attempts) == 2
    first, last = map(given, attempts)
    assert min(first) == 1 and min(last) == max(first) + 1 and max(last) < 24
    assert result["end"]["type"] == "error" and not lh.cloud.bodies


def test_why_bad_reply_after_dispatch_does_not_trigger_page_retry(lh, env):
    c = lh.client()
    archives(lh, env)
    budget(lh)
    result, rec = submit(lh, c, '{"is":', QUESTION)  # Real dispatch to the local stub, truncated JSON.
    attempt, = lh.local.asked(WHICH)
    assert 1 <= len(given(attempt)) < 24 and len(attempt) <= BUDGET
    assert result["end"]["type"] == "error" and not lh.cloud.bodies
    assert "context_limit" not in result["end"]["detail"] and rec["status"] == "failed"
    assert result["end"]["error"] == rec["error_code"] == "local_model"
    rejected(rec, 1, 24, BUDGET)
    assert all(row["count"] > len(given(attempt)) for row in rec["why_rejected"])
    assert not rec.get("budget_rejection")


def test_why_budget_named_error_from_the_model_is_not_a_preflight_rejection(lh, env):
    from local_helper.inference import BadAnswer

    c = lh.client()
    for name in ("甲", "乙", "丙"):
        put(lh, env, name)
    budget(lh)

    def dispatched(prompt):
        raise BadAnswer("context_limit")

    result, rec = submit(lh, c, dispatched, QUESTION)
    attempt, = lh.local.asked(WHICH)
    assert list(given(attempt)) == [1, 2, 3]
    assert result["end"]["type"] == "error" and not lh.cloud.bodies
    assert result["end"]["error"] == rec["error_code"] == "local_model"
    assert not rec.get("why_rejected")


def test_why_one_item_over_budget_preserves_the_committed_receipt(lh):
    from test_agent_kernel import create, head, plan
    from test_stage3_actions import counts
    from test_stage4_sources import audit

    c, conv, mid = lh.client(), uid(), uid()
    title = "核对分卷单据"
    text = f"请提醒我{title}，另请回答{QUESTION}"
    budget(lh, limit=1)
    lh.local.plan = dict(plan(create(title)).model_dump(), supplement=True)
    lh.local.answers[WHICH] = {"is": why.NONE, "n": []}
    first = follow(c.send(conv, mid, text))
    prior = len(lh.local.prompts)
    replay = follow(c.send(conv, mid, text))
    assert len(lh.local.prompts) == prior and not lh.local.asked(WHICH) and not lh.cloud.bodies
    effect, = audit(lh, conv)["outcome"]["effects"]
    rid = effect["id"]
    item = head(lh, rid)["payload"]
    assert item["text"] == title and item["status"] == "active" and counts(lh, rid) == (1, 0)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    detail = first["end"]["detail"]
    assert all(word in detail for word in (rid, title, "已执行", "1 件已经办了"))
    for end in (replay["end"], lh.app._replay(conv, 1)[-1]):
        assert end["type"] == "error" and end["error"] == first["end"]["error"] and end["detail"] == detail
    with lh.env.pool.connection() as conn:
        rec = ledger.turn_head(conn, conv, 1)["payload"]
    no_fit(rec, first["end"])
    assert title not in json.dumps(rec["why_rejected"], ensure_ascii=False)


def test_why_revocation_after_a_smaller_page_fits_blocks_its_dispatch(lh, env, monkeypatch):
    c = lh.client()
    archives(lh, env)
    budget(lh)
    renderer = lh.app.assistant.renderer
    prepare = renderer.prepare
    attempts, ready = [], []

    def check(task):
        if task.name != "why":
            return prepare(task)
        attempts.append(len(task.context["things"].splitlines()))
        dispatch = prepare(task)
        ready.append(attempts[-1])
        revoke(env, c.device_id)  # After metering, immediately before the real dispatch guard.
        return dispatch

    monkeypatch.setattr(renderer, "prepare", check)
    with pytest.raises(wire.Incomplete):
        submit(lh, c, {"is": why.NONE, "n": []}, QUESTION)
    assert attempts[0] == 24 and ready == [attempts[-1]] and 0 < ready[0] < 24
    assert not lh.local.asked(WHICH) and not lh.cloud.bodies
