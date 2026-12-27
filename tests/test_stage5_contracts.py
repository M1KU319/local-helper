"""Contract checks start from the actual form delivered by the signed planner."""
import jsonschema
import pytest
from pydantic import ValidationError

from local_helper import runtime
from local_helper.contracts import Choice, Conflict
from local_helper.secretary import memory, FACT
from test_agent_kernel import accepted, commit, lh, plan


def fact(value_type="号码", value="蓝榆七号", **extra):
    return dict(tool="remember", kind="fact", line="资料箱标识是蓝榆七号", replaces=None, version=None,
                starts=None, ends=None, values=[dict(type=value_type, value=value, **extra)])


def test_private_value_form():
    form = runtime.tool_form(Choice, ["remember"])
    fields = form["$defs"]["PrivateValue"]["properties"]
    assert tuple(fields["type"].get("enum", ())) == memory.VALUE_TYPES
    validator = jsonschema.Draft202012Validator(form)
    for name in memory.VALUE_TYPES:
        validator.validate(dict(actions=[fact(name)], question=None))
    assert not validator.is_valid(dict(actions=[fact("临时编号")], question=None))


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
