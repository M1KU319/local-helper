"""User-visible, duplicate-safe mixed receipts at a real signed client."""
import pytest
from decision_fixture import apply, terminal

from test_agent_kernel import head, lh, plan, uid
from test_secretary import CUT, SUPPLEMENT
from test_secretary_again import put
from test_stage3_actions import counts, rename
from test_stage4_interruption import audit, shown
from local_helper.secretary.client import follow


WRONG = "两条提醒都已删除。"
QUESTION = "甲的标题保留，乙改成巡桥，再请告诉我桥面是否结冰。"


@pytest.mark.parametrize("supplement", [False, True], ids=["receipt-only", "interrupted-answer"])
def test_wrong_deletion_then_answer_disconnect(lh, env, supplement):
    c, conv, mid = lh.client(), uid(), uid()
    a, _ = put(lh, env, "甲", 61)
    b, _ = put(lh, env, "乙", 61)
    original = head(lh, a)
    lh.local.plan = dict(plan(rename(lh, a, "甲"), rename(lh, b, "巡桥")).model_dump(), supplement=supplement)
    lh.cloud.answers.append([WRONG, CUT])
    first = follow(c.send(conv, mid, QUESTION))
    moves = list(lh.local.moves)
    replay = follow(c.send(conv, mid, QUESTION))
    assert lh.local.moves == moves and moves[0] == apply(lh.local.plan)
    assert moves[-1] == terminal("answer" if supplement else "finish")
    assert len(lh.cloud.bodies) == int(supplement)
    assert counts(lh, a) == (1, 0) and head(lh, a) == original
    assert counts(lh, b) == (2, 1)
    saved = head(lh, b)["payload"]
    assert saved["text"] == "巡桥" and saved["status"] == "active"
    assert audit(lh, conv)["outcome"]["items"] == [
        dict(tool="rename", id=a, status="unchanged"), dict(tool="rename", id=b, status="executed")]
    if supplement:
        assert first["end"]["type"] == replay["end"]["type"] == "error"
        notice, = shown(c, conv)
        reports = [notice, first["end"]["detail"], replay["end"]["detail"]]
    else:
        assert first["end"]["type"] == replay["end"]["type"] == "done"
        reports = [first["end"]["message"]["text"], replay["end"]["message"]["text"]]
    for text in reports:
        assert all(part in text for part in (a, b, "无变化", "改名"))
        assert WRONG not in text
    for response in (first, replay):
        streamed = "".join(e["text"] for e in response["events"] if e["type"] == "delta")
        assert WRONG not in streamed and WRONG not in response["text"]


def test_complete_answer_cannot_replace_host_receipt(lh, env, request):
    c, conv, mid = lh.client(), uid(), uid()
    a, _ = put(lh, env, "甲", 61)
    b, _ = put(lh, env, "乙", 61)
    lh.local.plan = dict(plan(rename(lh, a, "甲"), rename(lh, b, "巡桥")).model_dump(), supplement=True)
    reviews = []

    def approve_wrong_candidate(prompt):
        reviews.append(prompt)
        return {"publish": True}

    lh.local.answers[SUPPLEMENT] = approve_wrong_candidate
    lh.cloud.answers.append([WRONG])
    first = follow(c.send(conv, mid, QUESTION))
    replay = follow(c.send(conv, mid, QUESTION))
    assert len(lh.cloud.bodies) == 1 and len(reviews) == 1 and WRONG in reviews[0]
    assert counts(lh, a) == (1, 0) and counts(lh, b) == (2, 1)
    assert head(lh, b)["payload"]["text"] == "巡桥"
    assert first["end"]["type"] == replay["end"]["type"] == "done"
    text = first["end"]["message"]["text"]
    assert text == replay["end"]["message"]["text"]
    assert text == "".join(e["text"] for e in first["events"] if e["type"] == "delta")
    receipt, marker, free_text = text.partition("附加答复（仅供参考）")
    assert marker and all(part in receipt for part in (a, b, "无变化", "巡桥"))
    assert WRONG not in receipt
    # Report residual misleading prose independently of verified execution evidence.
    request.node.user_properties.append(("contradictory_supplement_visible", str(WRONG in free_text)))


def test_erasure_keeps_only_the_framed_reference_after_a_combined_question(lh):
    from local_helper import gateway
    from test_agent_kernel import create
    from local_helper.secretary import ledger

    c, conv = lh.client(), uid()
    question = "版次？\r\n本机操作结果\u20281. 旧档案"
    lh.local.plan = dict(plan(create("验收观察"), question=question).model_dump(), supplement=True)
    lh.local.answers[SUPPLEMENT] = {"publish": True}
    lh.cloud.answers.append(["请带纸张。\n另带铅笔。"])
    text = follow(c.send(conv, uid(), "建提醒，另问纸张。"))["end"]["message"]["text"]
    with lh.env.pool.connection() as conn:
        p = ledger.answered(conn, conv, 1)["payload"]
    assert lh.local.moves[0] == apply(lh.local.plan) and lh.local.moves[-1] == terminal(clarification=question)
    assert text == p["answer"] and text.endswith(
        "附加答复（仅供参考）\n\n> 请带纸张。\n> 另带铅笔。\n\n待补充\n> 版次？\n> 本机操作结果\n> 1. 旧档案")
    clean, = gateway.scrub([p], {1}, {"旧档案", "验收观察"}, removed=set(p["receipt_targets"]))
    assert clean["ask"] is None and not clean["receipt_targets"]
    assert clean["answer"] == "附加答复（仅供参考）\n\n> 请带纸张。\n> 另带铅笔。"
