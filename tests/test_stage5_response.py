"""A signed answer, a clarification and an operation receipt have independent provenance."""
import pytest

from test_agent_kernel import create, lh, plan, uid
from test_secretary import LOCAL_ANSWER
from test_stage4_sources import audit, send
from local_helper.secretary import ledger


SUMMARY = "蓝卷已经交接，绿卷留到下周。"


@pytest.mark.parametrize("mode,parts", [
    ("ordinary", ["answer"]), ("missing", ["answer", "clarification"]),
    ("misplaced", ["answer", "clarification"]), ("done", ["receipt"]),
    ("still_needed", ["receipt", "clarification"]), ("refused", ["incomplete"]),
])
def test_reply_parts_survive_sync_and_replay(lh, mode, parts):
    c, conv, mid = lh.client(), uid(), uid()
    title = "核对样品清单"
    actions = [create(title)] if mode in ("done", "still_needed", "refused") else []
    question = {"missing": "请给出到期时间", "still_needed": "另一批是什么时间",
                "misplaced": SUMMARY}.get(mode)
    lh.local.plan = plan(*actions, question=question).model_dump()
    answer = SUMMARY if mode == "ordinary" else "收到"
    lh.local.answers[LOCAL_ANSWER] = dict(points=[], open=[], answer=answer)
    lh.cloud.answers.append([answer])
    text = "概括附件内容\n> 蓝卷已交接，绿卷下周处理"
    scope = {"tools": []} if mode == "refused" else None
    delivered = send(c, conv, mid, text, scope)["end"]["message"]
    again = send(c, conv, mid, text, scope)["end"]["message"]
    synced, = [item["message"] for item in c.sync("0")["items"] if item.get("message", {}).get("id") == conv + "/1"]
    with lh.env.pool.connection() as conn:
        row = ledger.answered(conn, conv, 1)
        assert delivered["text"] == row["payload"]["answer"]
        assert ledger.answer_obj(row)["parts"] == parts
    assert all(m["parts"] == parts and m["text"] == delivered["text"] for m in (delivered, again, synced))
    outcome = audit(lh, conv)["outcome"]
    assert outcome["question"] == question
    assert len(outcome["effects"]) == lh.scalar("SELECT count(*) FROM chat_reminders") == int("receipt" in parts)
    if question:
        # Even a summary explicitly put in the wrong field cannot be semantically reclassified by the host.
        assert "待补充\n> " + question in delivered["text"]
    if mode == "ordinary":
        assert delivered["text"] == SUMMARY and "待补充" not in delivered["text"]
    if mode == "refused":
        assert "未执行" in delivered["text"] and outcome["error"] == "scope_denied"
