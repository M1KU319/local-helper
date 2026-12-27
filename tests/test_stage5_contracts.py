"""Exercise the typed contracts actually delivered on the signed model transport."""
import jsonschema
import pytest
from decision_fixture import apply, packet, terminal
from pydantic import ValidationError

from local_helper.contracts import Conflict
from local_helper.secretary import memory, FACT
from test_agent_kernel import accepted, commit, lh, plan, uid
from test_stage4_sources import audit, send


def fact(value_type="号码", value="蓝榆七号", **extra):
    return dict(tool="remember", kind="fact", line="资料箱标识是蓝榆七号", replaces=None, version=None,
                starts=None, ends=None, values=[dict(type=value_type, value=value, **extra)])


def test_private_value_form(lh):
    c, conv, mid = lh.client(), uid(), uid()
    commands = dict(actions=[fact()])
    steps = [terminal("describe", name="changes.apply"), apply(commands), terminal("finish")]
    proposals = iter(steps)
    lh.local.decision = lambda _: next(proposals)
    scope = dict(tools=["remember"], local_only=True)
    first = send(c, conv, mid, "记住资料箱标识", scope)
    assert send(c, conv, mid, "记住资料箱标识", scope)["text"] == first["text"]
    assert lh.local.moves == steps and not lh.cloud.bodies
    offer, described, done = [packet(p)["input"] for p in lh.local.decisions]
    assert "changes.apply" in offer["tools"] and not offer["steps"]
    assert not described["steps"]
    form = described["description"]["input"]
    assert set(form["properties"]) == {"actions"}
    fields = form["$defs"]["PrivateValue"]["properties"]
    assert tuple(fields["type"].get("enum", ())) == memory.VALUE_TYPES
    validator = jsonschema.Draft202012Validator(form)
    for name in memory.VALUE_TYPES:
        validator.validate(dict(actions=[fact(name)]))
    assert not validator.is_valid(dict(actions=[fact("临时编号")]))
    assert not validator.is_valid(dict(commands, question="不能放进工具参数"))
    result, = done["steps"]
    assert result["name"] == "changes.apply" and result["code"] == "ok"
    effect, = audit(lh, conv)["outcome"]["effects"]
    assert result["data"]["effects"] == [effect] and effect["id"] in first["text"]
    with lh.env.pool.connection() as conn:
        entry = memory.head(conn, FACT, effect["id"])
    assert entry["line"] == fact()["line"] and entry["values"] == fact()["values"]


def test_reject_unrepresentable_value_before_any_write(lh):
    run = accepted(lh, lh.client().device_id)
    with pytest.raises(ValidationError) as bad:
        plan(fact("临时编号"))
    assert any(error["loc"][-3:] == ("values", 0, "type") for error in bad.value.errors())
    with pytest.raises(Conflict, match="invalid_private_value") as absent:
        commit(lh, run, plan(fact(value="这段不在正文")))
    assert absent.value.result.evidence["field"] == ["values", 0, "value"]
    with lh.env.pool.connection() as conn:
        assert not memory.heads(conn, (FACT,))
    result = commit(lh, run, plan(fact()))
    with lh.env.pool.connection() as conn:
        entry = memory.head(conn, FACT, result.evidence["effects"][0]["id"])
        assert entry["values"] == [{"type": "号码", "value": "蓝榆七号"}]
        assert entry["line"] == fact()["line"]


@pytest.mark.parametrize(("invalid", "field", "code"), [
    (fact("临时编号"), "type", "invalid_schema"),
    (fact(value="这段不在正文"), "value", "invalid_private_value"),
])
def test_signed_invalid_private_value_can_be_corrected_before_the_only_write(lh, invalid, field, code):
    c, conv, mid = lh.client(), uid(), uid()
    bad, fixed = (apply(dict(actions=[a])) for a in (invalid, fact()))

    def decide(prompt):
        request = packet(prompt)
        steps = request["input"]["steps"]
        if not steps:
            return bad
        if len(steps) == 1:
            failed, = steps
            assert failed["state"] == "failed" and failed["code"] == code and failed["retryable"]
            assert not failed["data"].get("effects")
            with lh.env.pool.connection() as conn:
                assert not memory.heads(conn, (FACT,))
            error, = request["attempts"]
            assert error["raw"] == bad and error["result"]["code"] == code
            evidence = failed["evidence"]
            paths = [entry["path"] for entry in evidence.get("fields", [])] or [evidence["field"]]
            assert any(path[-3:] == ["values", 0, field] for path in paths)
            return fixed
        assert steps[-1]["state"] == "confirmed" and steps[-1]["code"] == "ok"
        return terminal("finish")

    lh.local.decision = decide
    scope = dict(tools=["remember"], local_only=True)
    result = send(c, conv, mid, "保存资料箱的标识", scope)
    assert send(c, conv, mid, "保存资料箱的标识", scope)["text"] == result["text"]
    assert lh.local.moves == [bad, fixed, terminal("finish")] and not lh.cloud.bodies
    record = audit(lh, conv)
    assert [e["result"]["code"] for e in record["found"]] == [code, "ok"]
    effect, = record["outcome"]["effects"]
    assert effect["id"] in result["text"]
    with lh.env.pool.connection() as conn:
        assert len(memory.heads(conn, (FACT,))) == 1
        kept = memory.head(conn, FACT, effect["id"])
    assert kept["line"] == fact()["line"] and kept["values"] == fact()["values"]
