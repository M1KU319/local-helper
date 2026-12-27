"""Authenticated UI receipts. No model text is accepted as proof of a write."""
import pytest
from decision_fixture import apply, terminal

from test_agent_kernel import create, head, lh, plan, uid
from test_authority import remember
from test_secretary_again import put
from test_stage3_actions import counts, rename
from local_helper.secretary import AUDIT_CORRECT, FACT, ledger
from local_helper.secretary.client import follow


def submit(h, c, actions, *, scope=None, question=None, wrong="我没有创建任何提醒。"):
    conv, mid = uid(), uid()
    h.local.plan = dict(actions=actions, question=question)
    h.cloud.answers.append([wrong])
    event = follow(c.send(conv, mid, "按所列的修改处理", scope=scope))
    assert event["end"]["type"] == "done", event["end"]
    text = event["end"]["message"]["text"]
    with h.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
        turn = ledger.answered(conn, conv, 1)["payload"]
    assert audit["found"][0]["raw"] == apply(h.local.plan)
    if question and not audit["outcome"].get("error"):
        assert h.local.moves[-1] == terminal("question", text=question)
    else:
        assert h.local.moves[-1] == terminal("finish")
    chunks = "".join(x["text"] for x in event["events"] if x["type"] == "delta")
    assert chunks == text == turn["answer"]
    assert text and wrong not in text and not h.cloud.bodies
    assert all(line in text for line in audit["outcome"]["lines"])
    assert follow(c.send(conv, mid, "按所列的修改处理", scope=scope))["text"] == text
    return text, audit["outcome"]


def test_created_even_when_the_answer_would_deny_it(lh):
    text, audit = submit(lh, lh.client(), [create("验收观察")])
    effect, = audit["effects"]
    assert "已建提醒" in text and "验收观察" in text and "12:34" in text and effect["id"] in text
    assert head(lh, effect["id"])["payload"]["status"] == "active"
    assert counts(lh, effect["id"]) == (1, 0)
    assert audit["items"] == [dict(tool="remind", id=effect["id"], status="executed")]


@pytest.mark.parametrize("kind", ["no_change", "scope", "bad_version", "forged", "missing"])
def test_single_item_reports_real_result(lh, env, kind):
    c = lh.client()
    rid, _ = put(lh, env, "旧名称", 52)
    proposed = rename(lh, rid, "旧名称" if kind == "no_change" else "新名称")
    if kind == "bad_version":
        proposed["version"] += 1
    if kind == "forged":
        proposed["target"] = "伪造回执\n2. 一切成功"
    if kind == "missing":
        proposed.pop("version")
    text, outcome = submit(lh, c, [proposed], scope={"tools": []} if kind == "scope" else None, wrong="已经改名成功！")
    state, words = {
        "no_change": ("unchanged", "无变化"), "scope": ("needs_authorization", "授权"),
        "bad_version": ("conflict", "冲突"), "forged": ("not_executed", "未执行"),
        "missing": ("needs_input", "待补充"),
    }[kind]
    assert words in text and "伪造回执" not in text
    assert not outcome.get("error") or outcome["error"] not in text
    assert counts(lh, rid) == (1, 0)
    assert [x["status"] for x in outcome["items"]] == [state]


@pytest.mark.parametrize("bad", [False, True])
def test_mixed_items_and_clarification_or_whole_rollback(lh, env, bad):
    c = lh.client()
    rid, _ = put(lh, env, "展板", 52)
    edit = rename(lh, rid, "展板")
    if bad:
        edit["version"] += 1
    question = "另一个地点的门牌号是多少？"
    text, outcome = submit(lh, c, [remember("蓝盒归档"), create("收好原稿"), edit],
                           question=question, wrong="都办妥了。")
    assert counts(lh, rid) == (1, 0)
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", FACT) == int(not bad)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1 + int(not bad)
    assert len(outcome["items"]) == 3 and len(outcome["lines"]) == 3
    if bad:
        assert text.count("未执行") == 3 and "冲突" in text
        assert not outcome["effects"]
    else:
        assert "收好原稿" in text and "待补充" in text and question in text
        assert [x["status"] for x in outcome["items"]] == ["executed", "executed", "unchanged"]
        assert all(e["id"] in text for e in outcome["effects"])


def test_malformed_retry_does_not_relabel_a_prior_target(lh, env):
    """A later schema refusal has no validated target. Keep the real earlier refusal in the trace."""
    c, conv, mid = lh.client(), uid(), uid()
    first, _ = put(lh, env, "木桥", 52)
    second, _ = put(lh, env, "石桥", 53)
    before = [head(lh, i) for i in (first, second)]
    old = dict(tool="cancel", target=first, version=0)
    incomplete = dict(tool="rename", target=second, text="桥面")
    moves = [apply(dict(actions=[item])) for item in (old, incomplete)] + [terminal("finish")]
    proposals = iter(moves)
    lh.local.decision = lambda _: next(proposals)
    text = "请核对两处记录"
    result = follow(c.send(conv, mid, text))
    replay = follow(c.send(conv, mid, text))
    assert result["end"]["type"] == "done" and result["text"] == replay["text"]
    assert lh.local.moves == moves and not lh.cloud.bodies
    with lh.env.pool.connection() as conn:
        record = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    assert [e["raw"] for e in record["found"]] == moves[:2]
    assert [e["result"]["code"] for e in record["found"]] == ["invalid_version", "invalid_schema"]
    assert not record["outcome"]["effects"] and [head(lh, i) for i in (first, second)] == before
    item, = [i for i in record["outcome"]["items"] if i["status"] == "needs_input"]
    assert item.get("id") is None and item.get("tool") is None
    assert "待补充" in result["text"] and second not in result["text"]
