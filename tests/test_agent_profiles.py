"""Wire compatibility, configured assistance and date tools, with no live providers."""
import json
import shutil
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from local_helper import inference, runtime
from local_helper.contracts import Policy, Reply, Conflict, Followups, Memo, Plan, Result, Schedule, Search
from local_helper.secretary import tools


@pytest.mark.parametrize("model", [None, "new/provider", "../x", "mistral-5-nano", "qwen4-35b-a3b"])
def test_default_is_provider_independent(model):
    assert inference.profile(model) == inference.profile(None)


@pytest.mark.parametrize("contract", [Plan, Search, Memo, Followups])
def test_schemas(contract):
    form = runtime.tool_form(contract, inference.profile(None).tools)
    jsonschema.Draft202012Validator.check_schema(form)
    assert form["additionalProperties"] is False


def test_override_tools_prompts_and_wire(tmp_path):
    shutil.copytree(inference.PROFILES / "default", tmp_path / "default")
    (tmp_path / "sample").mkdir()
    (tmp_path / "sample/profile.toml").write_text('''version = 2
system = "alternate"
tools = ["skip"]
output = "wrapped"
examples = ["example"]
review = "reflect"
planning = "step"
history = 0
memory = "none"
retries = 0
[tokens]
actions = 100
[effort]
actions = "high"
''')
    settings = inference.profile("sample", tmp_path)
    class Backend:
        def ask(self, data, tokens, abort, *, schema, think, system):
            assert (tokens, think, system) == (100, "high", "alternate")
            assert "step\nexample\nreflect" in data[0]["text"]
            assert "Create" not in schema["$defs"]
            assert schema["$defs"]["Change"]["properties"]["tool"]["enum"] == ["skip"]
            payload = {"result": {"actions": [], "question": None}}
            jsonschema.validate(payload, schema)
            return payload, {"completion_tokens": 12}, None
    trace = []
    session = runtime.configured(inference.VisionModel(Backend()), "sample", settings)
    result = session.run("actions", {}, Plan, lambda p: Result("ok", p.model_dump()), trace)
    sent = {"actions": [], "question": None}
    assert trace[0]["raw"] == {"result": sent}
    assert trace[0]["decision"] == sent
    assert result.evidence == {**sent, "supplement": False}
    assert inference.profile(None).system != "alternate"


def test_unknown_write_error_never_retries():
    class Backend:
        def decide(self, *args):
            return Reply({"actions": [], "question": None})
    def fail(_):
        raise OSError("outcome unknown")
    trace = []
    with pytest.raises(OSError):
        runtime.Assistant(Backend(), policy=Policy(retries=3)).run("actions", {}, Plan, fail, trace)
    assert len(trace) == 1 and trace[0]["result"]["code"] == "interrupted"


@pytest.mark.parametrize("at,code", [("2030-03-10T02:15", "nonexistent_time"), ("2030-11-03T01:12", "ambiguous_time"),
                                     ("2030-02-30T10:01", "invalid_time")])
def test_unrepresentable_clock_is_evidence(at, code):
    with pytest.raises(Conflict) as e:
        tools.instant(at, ZoneInfo("America/New_York"))
    assert e.value.result.code == code and e.value.result.evidence["at"] == at


def test_frozen_search_replay():
    from pathlib import Path
    original = json.loads((Path(__file__).resolve().parents[1]/"evaluation/baseline.json").read_text())
    for row in original:
        raw = {k: row["raw"][k] for k in ("keywords", "from", "to")}
        decision = Search.model_validate(raw)
        if raw["from"] and raw["to"] and raw["from"] >= raw["to"]:
            with pytest.raises(Conflict, match="invalid_range"):
                tools.bounds(decision, timezone.utc)
        else:
            actual = tools.bounds(decision, timezone.utc)
            assert actual["keywords"] == raw["keywords"]
            for k in ("from", "to"):
                assert actual[k] == (raw[k] and datetime.fromisoformat(raw[k]).replace(tzinfo=timezone.utc))


def test_optional_planning_cannot_issue_an_action():
    class Provider:
        def decide(self, task, abort):
            if task.name == "outline":
                return Reply({"steps": ["inspect"], "checks": ["clock"]}, {"tokens": 5})
            assert task.context["outline"]["steps"] == ["inspect"]
            return Reply({"actions": [], "question": None}, {"tokens": 10})

    trace, executed = [], []
    def commit(plan):
        executed.append(plan)
        return Result("ok", {})

    policy = Policy(workflow="outline", retries=0)
    assert runtime.Assistant(Provider(), policy=policy).run("actions", {}, Plan, commit, trace).code == "ok"
    assert [e["task"] for e in trace] == ["outline", "actions"]
    assert len(executed) == 1 and isinstance(executed[0], Plan)

    class Unauthorized(Provider):
        def decide(self, *args):
            return Reply({"steps": [], "checks": [], "granted": True})

    assert runtime.Assistant(Unauthorized(), policy=policy).run("actions", {}, Plan, commit, []).code == "invalid_schema"
    assert len(executed) == 1
