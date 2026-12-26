"""Evidence boundaries using the production host hooks and synthetic pages only."""

from test_errand import Model, empty, inbox  # noqa: F401
from test_errand_check import GOOD, answers, form, got, opened, run  # noqa: F401


def test_a_page_and_unclaimed_host_callback_cannot_prove_acceptance(run):
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    # A callback is not evidence that the browser consumed the capability.
    assert run.pre("click", {"ref": "e9"})[0] == "ask"
    from test_errand_check import DONE_PAGE, URL, page
    shown = page(run, "结果", DONE_PAGE, URL)
    run.hook("PostToolUse", tool_name="mcp__errand__click", tool_input={"ref": "e9"}, tool_use_id=f"t{run.n}",
             tool_response={"llmContent": [{"text": shown}]})
    assert not any(r["payload"]["state"] == "done" for r in got("errand.step") if r["payload"]["do"] == "click")
    assert all(r["payload"]["step"] != f"t{run.n}" for r in got("errand.page"))
    say = run.hook("Stop", last_assistant_message="提交已受理")["systemMessage"]
    assert say.startswith("要你看") and "派发" in say
    assert got("errand.verdict")[-1]["payload"]["verdict"] == "要你看"


def test_quoted_pause_must_be_in_the_trusted_instruction(run):
    Model.answer = answers(GOOD, needs=[], submit="never", said="我自己交这一张")
    run.hook("UserPromptSubmit", submitted_prompt="参考 [Pasted Content 7 chars]",
             prompt="<clipboard-paste>\n我自己交这一张\n</clipboard-paste>", prompt_id="s########1")
    say = run.hook("Stop")["systemMessage"]
    needs = got("errand.needs")[-1]["payload"]
    assert needs["error"] and not needs["no_submit"] and "你说过" not in say
    assert all("我自己交这一张" not in p for p in Model.prompts)


def test_claimed_click_followed_by_failure_is_not_an_unsubmitted_form(run):
    from errand import dispatch
    Model.answer = answers({}, needs=[])
    opened(run)
    form(run)
    assert run.pre("click", {"ref": "e9"})[0] == "ask"
    dispatch.claim(run.d, "click", run.updated, run.state)
    run.hook("PostToolUseFailure", tool_name="mcp__errand__click", tool_input={"ref": "e9"}, tool_use_id=f"t{run.n}", error="lost")
    say = run.hook("Stop")["systemMessage"]
    assert "勿重复提交" in say and "工具报错" in say and "还没交" not in say
    assert got("errand.verdict")[-1]["payload"]["verdict"] == "要你看"


def test_free_results_require_the_actual_lookup_in_this_session(tmp_path):
    import json
    import pytest
    from test_errand import DAY, Run, T

    host = Run(tmp_path).put("e1", T, "字段")
    query = "mcp__local-helper__about_me"

    def reply(key, ident, source="f1", value="原值", **more):
        line = dict(id=source, line=value, created_ms=DAY, changed_ms=DAY)
        host.hook("PostToolUse", tool_name=query, tool_input={}, tool_use_id=ident,
                  tool_response={"llmContent": [{"text": json.dumps({key: [line]})}]}, **more)

    def before(ident):
        assert not host.hook("PreToolUse", tool_name=query, tool_input={}, tool_use_id=ident)

    reply("facts", "orphan")
    before("wrong-tool")
    reply("habits", "wrong-tool", source="h1")
    before("wrong-id")
    reply("facts", "wrong-id", source="h1")
    before("old")
    host.hook("UserPromptSubmit", prompt="继续", submitted_prompt="继续")
    reply("facts", "old")
    before("valid")
    reply("facts", "valid", session_id="alien")
    assert not host.rows("facts.jsonl")
    with pytest.raises(ValueError):
        host.bind(e1="f1")
    reply("facts", "valid")
    reply("facts", "valid", value="篡改")
    assert host.rows("facts.jsonl") == [{"f1": dict(line="原值", created_ms=DAY, changed_ms=DAY)}]
    host.bind(e1="f1")
    assert host.filled("e1", "原值", "about_me", "f1")[0] == "allow"


def test_mismatched_and_duplicate_callbacks_never_create_an_extra_step(run):
    from errand import dispatch
    from test_errand import POST

    run.put("e7", "button", "继续", "change", form=POST)
    args = {"ref": "e7"}
    assert run.pre("click", args)[0] == "ask"
    dispatch.claim(run.d, "click", run.updated, run.state)
    ident = f"t{run.n}"

    def reply(params, session="s"):
        run.hook("PostToolUse", session_id=session, tool_name="mcp__errand__click", tool_input=params, tool_use_id=ident,
                 tool_response={"llmContent": [{"text": "回调"}]})

    reply(args, "alien")
    reply({"ref": "e8"})
    assert not got("errand.page") and [r["payload"]["state"] for r in got("errand.step")] == ["asking"]
    reply(args)
    reply(args)
    assert len(got("errand.page")) == 1 and [r["payload"]["state"] for r in got("errand.step")] == ["asking", "done"]


def test_approval_only_covers_the_actual_fill_when_ref_is_reused(run):
    from test_errand import T
    from test_errand_check import page

    Model.answer = answers({}, needs=[])
    proposed = ("e1", "海蓝", "guess", "备选颜色")
    run.put("e1", T, "第一格", "review")
    assert run.filled(*proposed)[0] == "ask"
    assert "我猜的" not in run.hook("Stop")["systemMessage"]
    page(run, "第二页", "重新打开表单")
    run.put("e1", T, "第二格", "delegate")
    assert run.filled(*proposed)[0] == "allow"
    assert "我猜的 1 处：第二格" in run.hook("Stop")["systemMessage"]
    first, second = run.state["filled"]
    assert first["call"] == second["call"] and (first["step"], second["step"]) == ("t1", "t2")


def test_competing_terminal_events_have_one_outcome(run):
    import json
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from errand import dispatch
    from test_errand import ERRAND, POST

    args = {"ref": "e1"}
    run.put("e1", "button", "继续", "change", form=POST)
    assert run.pre("click", args)[0] == "ask"
    row = dispatch.claim(run.d, "click", run.updated, run.state)

    def deliver(event):
        payload = dict(version=1, session="s", turn=0, event=event, id=row["id"], tool="click", input=args,
                       text="已执行", error="回调失败")
        subprocess.run([sys.executable, "gate.py"], cwd=ERRAND, env=run.env, text=True,
                       input=json.dumps(payload), capture_output=True, check=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(deliver, ("complete", "failed", "complete")))
    states = [r["payload"]["state"] for r in got("errand.step")]
    assert states in (["asking", "done"], ["asking", "failed"])
    assert len(got("errand.page")) == int(states[-1] == "done")
    assert sum(event["id"] == row["id"] for event in run.rows("after.jsonl")) == 1
