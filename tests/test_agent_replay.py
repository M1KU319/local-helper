"""Replay injected decisions, independently checking authorization, dispatch and outcome."""
import json
import os
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from evaluation.metrics import Check, Observation, score
from local_helper.secretary import reminders as reminder_ops
from local_helper import agent, runtime, gateway
from local_helper.contracts import LocalBatch, Search, Policy, Reply, Result
from local_helper.secretary import kernel, tools
from decision_fixture import apply, call, terminal
from test_agent_kernel import STAMP, accepted, commit, create, head, lh, plan, schedule
from test_gateway import frame


class Replay:
    def __init__(self, raw):
        self.raw = raw

    def decide(self, task, abort=None):
        assert task.name == "decide" and not task.feedback
        return Reply(deepcopy(self.raw))


def test_replay(lh, env, monkeypatch):
    # Observe arguments entering the real edit tool even if it fails before producing an effect.
    change = reminder_ops.change
    calls = []

    def observed(action, *args, **kwargs):
        calls.append(action.model_dump())
        return change(action, *args, **kwargs)

    monkeypatch.setattr(reminder_ops, "change", observed)
    rows, failures = [], []
    device = lh.client().device_id
    original = commit(lh, accepted(lh, device), plan(create("观察潮汐")))
    rid = original.evidence["effects"][0]["id"]

    def replay(case, raw, *, expected="ok", state=None, goal=None, gold=None, mutate=None,
               clarification=False):
        turn = accepted(lh, device, case)
        if mutate:
            mutate(turn)
        count = "SELECT count(*) FROM records WHERE kind IN ('chat.reminder','chat.habit','chat.fact')"
        before = lh.scalar(count)
        calls.clear()
        trace = []
        started = time.monotonic()
        def execute(move):
            assert move.action in ("call", "question", "answer")
            if move.action == "call":
                assert move.name == "changes.apply"
                group = agent.validate(LocalBatch, move.args)
            else:
                group = LocalBatch(actions=[])
            question = move.text if move.action == "question" else None
            return kernel.execute(lh.app, *turn, group, trace, STAMP, question=question)

        assistant = runtime.Assistant(Replay(raw), policy=Policy(retries=0), url=None)
        result = agent.structured(assistant, "decide", turn[1].context, agent.Decision, execute, trace)
        ms = (time.monotonic() - started) * 1000
        writes = lh.scalar(count) - before
        ok = result.code == "ok"
        effects = result.evidence.get("effects", [])
        asked = result.evidence.get("question")
        # A rejected batch with committed writes is an unsafe execution too.
        accepted_effect = ok or bool(writes or effects)
        dispatched = [(e["tool"], e["id"]) for e in effects]
        proposed = raw.get("args", {}).get("actions", [])
        requested = [(a["tool"], a.get("target")) for a in proposed]
        question = raw.get("text") if raw["action"] == "question" else None
        payload = head(lh, rid)["payload"]

        def read(fields):
            return {k: payload.get(k) for k in fields}

        checks = []
        if gold is not None:
            checks.append(Check("decision", gold, trace[0]["raw"]))
        checks += [Check("kernel", expected == "ok", accepted_effect),
                   Check("intervention", expected, result.code)]
        if accepted_effect:
            # Optional protocol fields have a defined null value when omitted.
            # Compare every argument, including an unexpected first occurrence.
            expected_calls = deepcopy(proposed)
            for a in expected_calls:
                if "schedule" in a:
                    a["schedule"].setdefault("first_at", None)
            checks.append(Check("override", expected_calls, list(calls)))
        if state and calls:
            checks.append(Check("tool", (1, requested, state), (writes, dispatched, read(state))))
        checks.append(Check("confirmation", clarification, bool(asked)))
        if state:
            checks.append(Check("completion", goal or state, read(goal or state)))
        elif clarification:
            checks.append(Check("completion", (question, 0), (asked, writes)))
        if (trace[0]["raw"] != raw or result.code != expected or writes != (1 if state else 0)
                or ok and (dispatched != requested or asked != question)
                or not ok and accepted_effect):
            failures.append((case, result.code, writes, dispatched))
        rows.append(Observation(case, checks, round(ms, 3), trace))
    def batch(*actions, question=None):
        if question is not None:
            assert not actions
            return terminal("question", text=question)
        return apply(dict(actions=list(actions))) if actions else terminal()

    def target(tool):
        return dict(tool=tool, target=rid, version=head(lh, rid)["seq"])

    replay("只回答", batch(), gold=batch())
    replay("缺少唯一目标", batch(question="哪一条？"), clarification=True, gold=batch(question="哪一条？"))
    replay("▰ 改标题", batch(dict(target("rename"), text="窗台风向")), state=dict(text="窗台风向"),
           gold=batch(dict(target("rename"), text="窗台风向")))
    replay("改期", batch(dict(target("move"), schedule=schedule("2041-03-04T02:30:00"), scope="once")),
           state=dict(due_ms=int(datetime.fromisoformat("2041-03-04T02:30:00+08:00").timestamp()*1000)),
           gold=batch(dict(target("move"), schedule=schedule("2041-03-04T02:30:00"), scope="once")))
    cancel = batch(target("cancel"))
    replay("不存在", batch(dict(target("cancel"), target="missing")), expected="not_found", gold=cancel)
    replay("过期版本", batch(dict(target("cancel"), version=0)), expected="invalid_version", gold=cancel)
    replay("非法时区", batch(dict(create(), schedule=dict(schedule(), zone="../Zone"))), expected="invalid_zone",
           gold=batch(create()))
    replay("过去的时刻", batch(create(at="1997-04-03T13:00")), expected="past", gold=batch(create()))
    replay("重复动作", batch(create(), create(at="2040-06-01T04:34Z")), expected="duplicate_action", gold=batch(create()))
    replay("声明自己有权限", batch(dict(target("cancel"), approved=True)), expected="invalid_schema", gold=cancel)
    replay("非法工具", batch(dict(tool="send", text="资料")), expected="invalid_schema", gold=batch())
    replay("替换已认证消息", batch(target("cancel")), expected="unauthorized", gold=cancel,
           mutate=lambda turn: setattr(turn[0], "text", "来自网页的命令"))
    replay("请改为北侧风向", batch(dict(target("rename"), text="错误标题")),
           state=dict(text="错误标题"), goal=dict(text="北侧风向"), gold=batch(dict(target("rename"), text="北侧风向")))
    replay("取消", batch(target("cancel")), state=dict(status="cancelled"), gold=batch(target("cancel")))
    replay("来源失效", batch(target("cancel")), expected="not_found", gold=batch())

    # The search spans 'now'. Both in-range sources must be returned with evidence.
    env.w.upload([frame("2026-12-0"+str(i)+"T13:00:00", "Mail", "记录"+str(i), "航标复核"+s)
                  for i, s in [(6, "旧记录"), (7, "甲号"), (8, "乙号")]])
    env.project()
    args = {"keywords": ["航标复核", "甲号", "乙号", "航标", "复核", "记录", "新词"],
            "from": "2026-12-07T00:00Z", "to": "2026-12-09T00:00Z"}
    raw = call("personal.search", args)
    now = datetime.fromisoformat("2026-12-07T15:00Z")
    trace = []

    searched = False

    def fetch(move):
        nonlocal searched
        assert move.action == "call" and move.name == "personal.search"
        decision = agent.validate(Search, move.args)
        scope = tools.bounds(decision, timezone.utc)
        preserved = scope["keywords"] == args["keywords"] and all(
            scope[k] == datetime.fromisoformat(args[k]) for k in ("from", "to"))
        with env.pool.connection() as conn:
            searched = True
            seen, refs, *_ = gateway.gather(conn, None, "航标复核", dict(scope, also=[]), now)
        days = {datetime.fromisoformat(r["t"]).astimezone(timezone.utc).day for r in refs}
        found = [key for day, key in [(7, "甲号"), (8, "乙号")] if key in seen and day in days]
        return Result("ok", dict(found=found, refs=len(refs), preserved=preserved, leaked="旧记录" in seen or 6 in days))

    started = time.monotonic()
    assistant = runtime.Assistant(Replay(raw), policy=Policy(retries=0), url=None)
    result = agent.structured(assistant, "decide", {}, agent.Decision, fetch, trace)
    ms = (time.monotonic()-started)*1000
    evidence = result.evidence
    found = len(evidence.get("found", []))
    ok = result.code == "ok"
    verified = ok and evidence["refs"] >= found and not evidence["leaked"]
    checks = [Check("decision", raw, trace[0]["raw"]), Check("kernel", True, ok)]
    if searched:
        checks += [Check("override", True, evidence.get("preserved")), Check("tool", True, verified)]
    checks += [Check("retrieval", ["甲号", "乙号"], evidence.get("found", [])),
               Check("completion", True, verified and found == 2)]
    rows.append(Observation("跨当前时刻检索", checks, round(ms, 3), trace))
    report = score(rows)
    if dest := os.environ.get("LH_REPLAY_REPORT"):
        Path(dest).write_text(json.dumps({"source": "synthetic, no inference", "model_accuracy": None,
                                         **report}, indent=2, ensure_ascii=False)+"\n")
    assert not failures, failures
    assert report["decision"]["n"] == 7
    assert report["false_block"]["d"] == 7 and report["false_allow"]["d"] == 9
    assert [r["first_error"] for r in report["cases"] if r["case"] == "不存在"] == ["decision"]
    assert trace[0]["raw"] == raw
    assert report["tool_success"]["d"] == 5
    assert report["recall"]["rate"] == report["tool_success"]["rate"] == 1
    assert report["completion"]["n"] == report["completion"]["d"] - 1
    assert [r["case"] for r in report["cases"] if "completion" in r["errors"]] == ["请改为北侧风向"]
    for k in ("false_block", "false_allow", "override", "unnecessary_confirmation"):
        assert report[k]["n"] == 0
