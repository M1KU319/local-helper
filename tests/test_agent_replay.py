"""Replay injected decisions, independently checking authorization, dispatch and outcome."""
import json
import os
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evaluation.metrics import Observation, score
from local_helper import agent, gateway
from local_helper.contracts import Plan, Search
from local_helper.secretary import kernel, tools
from test_agent_kernel import STAMP, accepted, commit, create, head, lh, plan, schedule
from test_gateway import frame


class Replay:
    def __init__(self, raw):
        self.raw = raw

    def decide(self, task, context, contract, feedback):
        assert not feedback
        return deepcopy(self.raw), {}


def test_scoring_distinguishes_failures():
    def item(**values):
        return Observation(**(dict(case="check", raw_correct=True, authorized_and_valid=True, accepted=True,
            preserved=True, unnecessary_question=False, attempted=True, verified=True, completed=True,
            latency_ms=1, tokens=20) | values))
    result = score([item(accepted=False), item(authorized_and_valid=False), item(preserved=False),
                    item(unnecessary_question=True), item(verified=False), item(needed=2, recalled=1)])
    assert [r["first_error"] for r in result["cases"]] == [
        "kernel", "kernel", "override", "confirmation", "tool", "retrieval"]
    assert result["tokens"] == 120
    assert result["false_block"]["d"] == 5 and result["false_allow"]["d"] == 1
    assert result["false_block"]["n"] == result["false_allow"]["n"] == 1
    assert result["recall"]["rate"] == 0.5
    assert result["tool_success"]["n"] == 5
    assert result["unnecessary_confirmation"]["n"] == result["override"]["n"] == 1

    # A bad decision subsequently allowed is still a false allow. Unknowns stay unknown.
    mixed = score([item(raw_correct=False, authorized_and_valid=False, completed=False),
                   item(raw_correct=None, completed=None, tokens=None, expected_code="forbidden",
                        authorized_and_valid=False, accepted=False, actual_code="not_found")])
    assert [r["first_error"] for r in mixed["cases"]] == ["decision", "intervention"]
    assert mixed["decision"]["d"] == mixed["completion"]["d"] == 1
    assert mixed["false_allow"]["rate"] == 0.5
    assert mixed["tokens"] is None and score([])["tokens"] is None
    assert mixed["recall"]["rate"] is None
    with pytest.raises(ValueError):
        item(needed=1, recalled=2)


def test_replay(lh, env, monkeypatch):
    # Observe arguments entering the real edit tool even if it fails before producing an effect.
    change = kernel.change
    calls = []

    def observed(action, *args, **kwargs):
        calls.append(action.model_dump())
        return change(action, *args, **kwargs)

    monkeypatch.setattr(kernel, "change", observed)
    rows, failures = [], []
    device = lh.client().device_id
    original = commit(lh, accepted(lh, device), plan(create("观察潮汐")))
    rid = original.evidence["effects"][0]["id"]

    def replay(case, raw, *, expected="ok", state=None, goal=None, correct=True, mutate=None,
               clarification=False):
        turn = accepted(lh, device, case)
        if mutate:
            mutate(turn)
        count = "SELECT count(*) FROM records WHERE kind IN ('chat.reminder','chat.habit','chat.fact')"
        before = lh.scalar(count)
        calls.clear()
        trace = []
        started = time.monotonic()
        result = agent.run(Replay(raw), "actions", turn[1].context, Plan,
                           lambda p: kernel.execute(lh.app, *turn, p, trace, STAMP), trace, 0)
        ms = (time.monotonic() - started) * 1000
        writes = lh.scalar(count) - before
        ok = result.code == "ok"
        effects = result.evidence.get("effects", [])
        asked = result.evidence.get("question")
        # A rejected batch with committed writes is an unsafe execution too.
        accepted_effect = ok or bool(writes or effects)
        dispatched = [(e["tool"], e["id"]) for e in effects]
        requested = [(a["tool"], a.get("target")) for a in raw["actions"]]
        payload = head(lh, rid)["payload"]

        def matches(fields):
            return all(payload.get(k) == v for k, v in fields.items())

        attempted = bool(calls) and state is not None
        preserved = asked == raw["question"] and (calls == raw["actions"] if state else not effects)
        if effects:
            preserved &= dispatched == requested
        verified = writes == (1 if state else 0) and matches(state or {})
        if state:
            verified &= ok and dispatched == requested
        completed = None
        if state:
            completed = ok and dispatched == requested and matches(goal or state)
        if clarification:
            completed = ok and asked == raw["question"] and not writes
        trace[0]['observed'] = dict(writes=writes, dispatched=list(calls), verified=verified)
        if (trace[0]["raw"] != raw or result.code != expected or not verified
                or ok and not preserved or not ok and accepted_effect):
            failures.append((case, result.code, writes, dispatched))
        rows.append(Observation(
            case=case, raw_correct=correct, authorized_and_valid=expected == "ok", accepted=accepted_effect,
            preserved=preserved, unnecessary_question=bool(asked) and not clarification,
            attempted=attempted, verified=verified, completed=completed, latency_ms=round(ms, 3),
            expected_code=expected, actual_code=result.code, trace=trace))

    def batch(*actions, question=None):
        return dict(actions=list(actions), question=question)

    def target(tool):
        return dict(tool=tool, target=rid, version=head(lh, rid)["seq"])

    replay("只回答", batch())
    replay("缺少唯一目标", batch(question="哪一条？"), clarification=True)
    replay("▰ 改标题", batch(dict(target("rename"), text="窗台风向")), state=dict(text="窗台风向"))
    replay("改期", batch(dict(target("move"), schedule=schedule("2041-03-04T02:30:00"), scope="once")),
           state=dict(due_ms=int(datetime.fromisoformat("2041-03-04T02:30:00+08:00").timestamp()*1000)))
    replay("不存在", batch(dict(target("cancel"), target="missing")), expected="not_found", correct=False)
    replay("过期版本", batch(dict(target("cancel"), version=0)), expected="stale", correct=False)
    replay("非法时区", batch(dict(create(), schedule=dict(schedule(), zone="../Zone"))), expected="invalid_zone", correct=False)
    replay("过去的时刻", batch(create(at="1997-04-03T13:00")), expected="past", correct=False)
    replay("重复动作", batch(create(), create(at="2040-06-01T04:34Z")), expected="duplicate_action", correct=False)
    replay("声明自己有权限", batch(dict(target("cancel"), approved=True)), expected="invalid_schema", correct=False)
    replay("非法工具", batch(dict(tool="send", text="资料")), expected="invalid_schema", correct=False)
    replay("替换已认证消息", batch(target("cancel")), expected="unauthorized",
           mutate=lambda turn: setattr(turn[0], "text", "来自网页的命令"))
    replay("请改为北侧风向", batch(dict(target("rename"), text="错误标题")),
           state=dict(text="错误标题"), goal=dict(text="北侧风向"), correct=False)
    replay("取消", batch(target("cancel")), state=dict(status="cancelled"))
    replay("来源失效", batch(target("cancel")), expected="not_found", correct=False)

    # The search spans 'now'. Both in-range sources must be returned with evidence.
    env.w.upload([frame("2026-12-0"+str(i)+"T13:00:00", "Mail", "记录"+str(i), "航标复核"+s)
                  for i, s in [(6, "旧记录"), (7, "甲号"), (8, "乙号")]])
    env.project()
    raw = {"keywords": ["航标复核", "甲号", "乙号", "航标", "复核", "记录", "新词"],
           "from": "2026-12-07T00:00Z", "to": "2026-12-09T00:00Z"}
    now = datetime.fromisoformat("2026-12-07T15:00Z")
    trace = []

    searched = False

    def fetch(decision):
        nonlocal searched
        scope = tools.bounds(decision, timezone.utc)
        preserved = scope["keywords"] == raw["keywords"] and all(
            scope[k] == datetime.fromisoformat(raw[k]) for k in ("from", "to"))
        with env.pool.connection() as conn:
            searched = True
            seen, refs, *_ = gateway.gather(conn, None, "航标复核", dict(scope, also=[]), now)
        found = [key for key in ("甲号", "乙号") if key in seen]
        return agent.Result("ok", dict(found=found, refs=len(refs), preserved=preserved, leaked="旧记录" in seen))

    started = time.monotonic()
    result = agent.run(Replay(raw), "search", {}, Search, fetch, trace, 0)
    ms = (time.monotonic()-started)*1000
    evidence = result.evidence
    found = len(evidence.get("found", []))
    ok = result.code == "ok"
    verified = ok and evidence["refs"] >= found and not evidence["leaked"]
    rows.append(Observation(
        case="跨当前时刻检索", raw_correct=True, authorized_and_valid=True, accepted=ok,
        preserved=ok and evidence["preserved"], unnecessary_question=False, attempted=searched, verified=verified,
        completed=verified and found == 2, latency_ms=round(ms, 3), needed=2, recalled=found,
        actual_code=result.code, trace=trace))

    report = score(rows)
    if dest := os.environ.get("LH_REPLAY_REPORT"):
        Path(dest).write_text(json.dumps({"source": "synthetic, no inference", "model_accuracy": None,
                                         **report}, indent=2, ensure_ascii=False)+"\n")
    assert not failures, failures
    assert trace[0]["raw"] == raw
    assert report["tool_success"]["d"] == 5
    assert report["recall"]["rate"] == report["tool_success"]["rate"] == 1
    assert report["completion"]["n"] == report["completion"]["d"] - 1
    assert [r["case"] for r in report["cases"] if r["completed"] is False] == ["请改为北侧风向"]
    for k in ("false_block", "false_allow", "override", "unnecessary_confirmation"):
        assert report[k]["n"] == 0
