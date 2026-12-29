"""Wire compatibility, configured assistance and date tools, with no live providers."""
import json
import shutil
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from local_helper import agent, inference, runtime
from local_helper.contracts import Policy, Reply, Conflict, Followups, LocalBatch, Memo, Search
from local_helper.tool_protocol import Receipt
from local_helper.reference import Runner
from local_helper.secretary import tools


@pytest.mark.parametrize("model", [None, "new/provider", "../x", "mistral-5-nano", "qwen4-35b-a3b"])
def test_default_is_provider_independent(model):
    assert inference.profile(model) == inference.profile(None)


@pytest.mark.parametrize("contract", [agent.Decision, LocalBatch, Search, Memo, Followups])
def test_schemas(contract):
    form = contract.model_json_schema()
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
history = 0
memory = "none"
retries = 0
[guidance]
decide = "step"
[prompt]
decide = "reflect"
[tokens]
decide = 100
[effort]
decide = "high"
''')
    settings = inference.profile("sample", tmp_path)
    from local_helper.secretary.turn import batch_schema

    class Host:
        def list_tools(self):
            return [{"name": "changes.apply"}]

        def describe_tool(self, name):
            assert name == "changes.apply"
            return batch_schema(settings)

    requested = {"action": "describe", "name": "changes.apply"}
    terminal = {"action": "finish"}

    class Backend:
        def ask(self, data, tokens, abort, *, schema, think, system):
            assert (tokens, think, system) == (100, "high", "alternate")
            assert "step\nreflect\nexample" in data[0]["text"]
            context = json.loads(data[0]["text"].splitlines()[-1])["input"]
            assert context["tools"] == ["changes.apply"]
            if "description" in context:
                form = context["description"]
                jsonschema.Draft202012Validator.check_schema(form)
                assert "Create" not in form["$defs"]
                assert form["$defs"]["Change"]["properties"]["tool"]["enum"] == ["skip"]
            payload = {"result": terminal if "description" in context else requested}
            jsonschema.validate(payload, schema)
            return payload, {"completion_tokens": 12}, None

    trace = []
    session = runtime.configured(inference.VisionModel(Backend()), "sample", settings, url=None)
    result = Runner(Host(), agent.Decisions(session, {}, trace=trace)).run()
    assert [event["raw"] for event in trace] == [{"result": requested}, {"result": terminal}]
    assert [event["decision"] for event in trace] == [requested, terminal]
    assert result["state"] == "finished" and not result["receipts"]
    assert inference.profile(None).system != "alternate"


def test_unknown_write_error_never_retries():
    class Backend:
        def decide(self, *args):
            return Reply({"followups": []})

    def fail(_):
        raise OSError("outcome unknown")

    trace = []
    with pytest.raises(OSError):
        agent.structured(runtime.Assistant(Backend(), policy=Policy(retries=3), url=None), "infer", {}, Followups, fail, trace)
    assert len(trace) == 1 and trace[0]["result"]["code"] == "interrupted"

    writes = []

    class Lost:
        def list_tools(self):
            return [{"name": "change"}]

        def call(self, name, args, key, timeout):
            writes.append(key)
            raise OSError("outcome unknown")

        def status(self, key):
            assert key == writes[0]
            return Receipt(key, "unknown", "transport_error")

        result = status

    runner = Runner(Lost(), lambda _: dict(action="call", name="change", args={}))
    for _ in range(2):
        assert runner.run()["state"] == "unknown" and len(writes) == 1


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


def test_tool_description_cannot_issue_an_action():
    """Inspecting a capability never applies a change or enlarges its authority."""
    calls = []

    class Host:
        def list_tools(self):
            return [{"name": "change"}]

        def describe_tool(self, name):
            assert name == "change" and not calls
            return {"checks": ["clock"]}

        def call(self, name, args, key, timeout):
            calls.append((name, args))
            return Receipt(key, "confirmed", "ok")

    class Provider:
        def decide(self, task, abort):
            assert task.name == "decide"
            if task.context["steps"]:
                assert task.context["steps"][0]["code"] == "ok"
                return Reply({"action": "finish"})
            if "description" not in task.context:
                return Reply({"action": "describe", "name": "change"})
            assert task.context["description"]["checks"] == ["clock"]
            return Reply({"action": "call", "name": "change", "args": {"time": 3}})

    trace = []
    run = Runner(Host(), agent.Decisions(runtime.Assistant(Provider(), url=None), {}, trace=trace))
    assert run.run()["state"] == "finished"
    assert [event["raw"]["action"] for event in trace] == ["describe", "call", "finish"]
    assert calls == [("change", {"time": 3})]

    class Unauthorized:
        def decide(self, *args):
            return Reply({"action": "describe", "name": "change", "granted": True})

    with pytest.raises(Conflict, match="invalid_schema"):
        Runner(Host(), agent.Decisions(runtime.Assistant(Unauthorized(), url=None), {})).run()
    assert calls == [("change", {"time": 3})]
