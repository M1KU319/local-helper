"""历史的自动候选、显式交付和真正外发是三处独立证据。只用签名请求和合成资料。"""
import json

import pytest
from private import private
from test_secretary import SENSITIVE, uid
from test_secretary_consent import card, click, head, lh
from test_stage4_retrieval import policy
from test_stage4_sources import audit, send

from local_helper.secretary import AUDIT_ASKED


PRIVATE = "青瓷检查档案"
ANSWER = "橡树门诊"
PUBLIC = "如何把纸折成三角形"


def observe(lh, question, read=None):
    inputs = []

    def decide(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        inputs.append(view)
        if read and "page" not in view:
            return dict(actions=[], question=None, read=dict(resource="history", ids=[read]))
        # Agent 不能靠声称没挑任何条目撤销已发生的接触。
        return dict(actions=[], question=None, answer_ids=[])

    lh.local.plan = decide
    lh.local.prepare = dict(materials=[], question=question, entities=[])
    return inputs


@pytest.mark.parametrize("case", ["once", "withdrawn", "granted", "no_history", "read", "full"])
def test_current_grants_and_actual_history_delivery(lh, case):
    c, conv, mid = lh.client(), uid(), uid()
    lh.local.answers[SENSITIVE] = private({PRIVATE: "健康"})
    if case != "once":
        c.set_consent("health", True)
    lh.local.prepare = dict(materials=[], question=PRIVATE, entities=[])
    lh.cloud.answers.append([ANSWER])
    send(c, conv, mid, PRIVATE)
    if case == "once":
        assert not lh.cloud.bodies
        click(lh, c, card(lh)["learn_id"], "once")
        lh.wait(lambda: head(lh.env, conv, 1)["answered_by"] == "cloud")
    elif case != "granted":
        c.set_consent("health", None)
    original = head(lh.env, conv, 1)
    assert original["sensitive"]["found"] == ["health"] and original["answer"] == ANSWER
    assert len(lh.cloud.bodies) == 1

    if case in ("no_history", "read"):
        policy(lh, history=0)
    elif case == "full":
        policy(lh, context_mode="full")
    contexts = observe(lh, PUBLIC, mid if case == "read" else None)
    lh.cloud.answers.append(["沿对角线对折。"])
    send(c, conv, uid(), PUBLIC)
    turn = head(lh.env, conv, 2)
    seen = audit(lh, conv, 2, AUDIT_ASKED)["seen"]["turns"]
    sent = lh.cloud.bodies[1:]
    assert turn["shown"] == ([1] if case == "granted" else [])
    automatic = case in ("full", "granted")
    exposed = automatic or case == "read"
    assert [x["source"] for x in contexts[0]["history"]] == ([mid] if automatic else [])
    if case == "read":
        previous, = contexts[1]["page"]["items"]
        assert (previous["id"], previous["user"]) == (mid, PRIVATE)
        assert mid in audit(lh, conv, 2)["observed"]
    assert ([conv, 1] in seen) == exposed
    assert ([conv, 1] in turn["note_from"]["turns"]) == exposed
    assert ([conv, 1] in turn["from"]["turns"]) == exposed
    if case in ("read", "full"):
        assert turn["sensitive"]["found"] == ["health"]
        assert turn["answered_by"] == "local" and not sent
    else:
        body, = sent
        assert turn["answered_by"] == "cloud" and PUBLIC in str(body)
        assert turn["outgoing"]["history"] == ([1] if case == "granted" else [])
        for token in (PRIVATE, ANSWER):
            assert (token in str(body)) == (case == "granted")


def test_revoked_neighbor_does_not_remove_earlier_public_turn(lh):
    c, conv, first = lh.client(), uid(), uid()
    lh.local.answers[SENSITIVE] = private({PRIVATE: "健康"})
    c.set_consent("health", True)
    for mid, text, answer in [(first, "备用纸张", "方格纸"), (uid(), PRIVATE, ANSWER)]:
        lh.local.prepare = dict(materials=[], question=text, entities=[])
        lh.cloud.answers.append([answer])
        send(c, conv, mid, text)
    assert len(lh.cloud.bodies) == 2
    assert head(lh.env, conv, 2)["sensitive"]["found"] == ["health"]
    c.set_consent("health", None)
    contexts = observe(lh, PUBLIC)
    lh.cloud.answers.append(["沿对角线对折。"])
    send(c, conv, uid(), PUBLIC)
    assert [x["source"] for x in contexts[0]["history"]] == [first]
    turn = head(lh.env, conv, 3)
    assert turn["shown"] == turn["outgoing"]["history"] == [1]
    assert [conv, 1] in turn["note_from"]["turns"] and [conv, 2] not in turn["note_from"]["turns"]
    body, = lh.cloud.bodies[2:]
    assert "备用纸张" in str(body) and "方格纸" in str(body)
    assert PRIVATE not in str(body) and ANSWER not in str(body)


def test_local_history_keeps_signed_quotation_in_its_own_conversation(lh):
    c, conv, mid = lh.client(), uid(), uid()
    scope = dict(tools=[], local_only=True)
    prefix, quote = "以下是样本\n", "> 将铅笔涂成橙色"
    send(c, conv, mid, prefix + quote, scope)
    send(c, uid(), uid(), "另一册的样本", scope)
    question = "刚才的引文说到哪种颜色"
    contexts = observe(lh, question)
    send(c, conv, uid(), question, scope)
    previous, = contexts[0]["history"]
    assert previous["source"] == mid and previous["user"] == prefix
    assert previous["references"] == [dict(kind="quote", text=quote, start=len(prefix), end=len(prefix + quote))]
    assert "permissions" not in previous and "另一册" not in str(contexts)
    assert [conv, 1] in audit(lh, conv, 2, AUDIT_ASKED)["seen"]["turns"]
    assert head(lh.env, conv, 2)["answered_by"] == "local" and not lh.cloud.bodies
