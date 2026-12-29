"""The configured context limit must include exactly what the adapter sends."""
import json

import httpx
import pytest
from conftest import reply

from local_helper import inference
from local_helper.rendering import Renderer
from local_helper.contracts import Conflict, Reply, Task
from local_helper.models import THINK_TOKENS
from local_helper.vision import Vision


def task(name):
    context = dict(question="合成问题", history="", things="", now="", calendar="", materials="", reminders=[],
                   facts=[], habits=[], opened="", note="", opening="unknown", said="", span="")
    if name == "why":
        context.update(remaining=0, more=False)
    return Task(name, context, inference.schema(answer=inference.STRING), stream=name == "answer")


def adapter(efforts, calls):
    def handle(request):
        calls.append((request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "stub", "reasoning": {"supported_efforts": efforts}}]})
        assert request.url.path == "/v1/chat/completions"
        return reply(calls[-1][1], {"answer": "已核对"})
    return inference.VisionModel(Vision("http://stub/v1", "stub", transport=httpx.MockTransport(handle)))


def limited(settings, name, tokens):
    return settings.model_copy(update={"token_limits": {name: tokens}})


@pytest.mark.parametrize("name,efforts,actual", [
    ("answer", ["none", "low"], "low"), ("why", ["none", "low"], "low"), ("infer", ["none", "low"], "low"),
    ("decide", ["none", "low"], "none"), ("decide", ["low"], "low"), ("answer", ["none"], "none"),
])
@pytest.mark.parametrize("short", [0, 1])
def test_http_reserve_matches_reasoning_at_the_limit(name, efforts, actual, short):
    calls, settings, job = [], inference.profile(None), task(name)
    model = adapter(efforts, calls)
    model.count_tokens = lambda request: 173
    reserve = settings.budget(name, job.schema)[0] + (THINK_TOKENS if actual != "none" else 0)
    agent = Renderer(model, limited(settings, name, 173 + reserve - short))
    if short:
        with pytest.raises(Conflict) as e:
            agent.decide(job)
        assert e.value.result.code == "context_limit"
        info = e.value.result.evidence
        assert [path for path, _ in calls] == ([] if actual == "none" else ["/v1/models"])
    else:
        answer = agent.decide(job)
        value = list(answer.value)[-1] if job.stream else answer.value
        assert value == {"answer": "已核对"}
        info = answer.usage["budget"]
        assert [path for path, _ in calls] == ["/v1/models", "/v1/chat/completions"]
        assert calls[-1][1]["max_tokens"] == reserve and calls[-1][1]["reasoning_effort"] == actual
    assert info["meter"] == "adapter" and info["input_tokens"] == 173
    assert info["reserve"] == reserve and info["token_limit"] == 173 + reserve - short


def test_interleaved_requests_share_no_reasoning_snapshot():
    efforts, calls = ["none"], []
    agent = Renderer(adapter(efforts, calls), inference.profile(None))
    first = agent.prepare(task("answer"))
    efforts[:] = ["low"]
    second = agent.prepare(task("answer"))
    for dispatch, expected in [(second, "low"), (first, "none")]:
        answer = dispatch(None)
        assert list(answer.value)[-1]["answer"] == "已核对"
        info = answer.usage["budget"]
        assert info["meter"] == "utf8_estimate"
        assert calls[-1][1]["reasoning_effort"] == expected
        assert calls[-1][1]["max_tokens"] == info["reserve"]
    assert [path for path, _ in calls] == ["/v1/models"] * 2 + ["/v1/chat/completions"] * 2


@pytest.mark.parametrize("custom", [True, False])
def test_replacement_adapter_can_report_a_different_reserve(custom):
    settings, job, sent = inference.profile(None), task("why"), []

    class Model:
        def infer(self, request, abort):
            sent.append(request)
            return Reply({"answer": "已核对"})

    model = Model()
    if custom:
        model.output_reserve = lambda request: request.tokens + 317
    info = Renderer(model, settings).decide(job).usage["budget"]
    assert info["meter"] == "utf8_estimate" and info["reserve"] == sent[0].tokens + (317 if custom else 0)
    with pytest.raises(Conflict, match="context_limit"):
        Renderer(model, limited(settings, job.name, info["input_tokens"] + info["reserve"] - 1)).decide(job)
    assert len(sent) == 1


def test_no_metadata_call_when_the_prompt_alone_is_too_long():
    calls = []
    agent = Renderer(adapter(["low"], calls), limited(inference.profile(None), "why", 1))
    with pytest.raises(Conflict, match="context_limit"):
        agent.decide(task("why"))
    assert calls == []


def test_adapter_may_not_reduce_the_requested_output():
    class Model:
        def output_reserve(self, request):
            return request.tokens - 1

        def infer(self, request, abort):
            pytest.fail("invalid reserve must never reach generation")

    with pytest.raises(ValueError, match="invalid output reserve"):
        Renderer(Model(), inference.profile(None)).decide(task("why"))


def invoke(assistant, job):
    if job.stream:
        return list(assistant.stream(job.name, job.context, job.schema, {}))
    return assistant.read(job.name, job.context, job.schema)


@pytest.mark.parametrize("name", ["why", "answer"])
def test_host_budget_rejection_is_not_an_answer_or_a_retry(name):
    from local_helper import gateway, runtime

    calls = []
    assistant = runtime.configured(adapter(["none"], calls), "stub", limited(inference.profile(None), name, 1), url=None)
    with pytest.raises(inference.ContextLimit) as exc:
        inference.asking(assistant, lambda: invoke(assistant, task(name)), tries=3)
    assert not calls and gateway.error_code(exc.value) == "context_limit"
    proof = exc.value.evidence
    assert proof["stage"] == name and proof["dispatched"] is False
    assert proof["input_tokens"] + proof["reserve"] > proof["token_limit"] == 1


@pytest.mark.parametrize("name", ["why", "answer"])
@pytest.mark.parametrize("error", [Conflict("context_limit"), inference.ContextLimit("why", {"size": 999})])
def test_dispatched_agent_cannot_claim_host_preflight_failure(name, error):
    from local_helper import gateway, runtime

    received = []

    class Agent:
        def decide(self, job, abort):
            received.append(job.name)
            if not job.stream:
                raise error

            def parts():
                yield {"answer": "already visible"}
                raise error

            return Reply(parts(), {})

    with pytest.raises(inference.BadAnswer) as exc:
        invoke(runtime.Assistant(Agent(), url=None), task(name))
    assert received == [name] and gateway.error_code(exc.value) == "local_model"
