"""./do 的关卡问本机模型要等的时候（errand/asking.py）：Qwen Code 的钩子 60 秒就断，断了工具照跑。没等到答案的一步不做，原样再来接着等同一问；
没有关卡给的号，会动手的工具一样都不做；他说的话先记下，再问模型。数据全是编的，模型是假的。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from basalt import MISTRAL
from test_errand import ERRAND, LOCAL, NODE, POST, SITE, Inbox, Model, Run, empty, home, inbox  # noqa: F401  fixture 带进来：往假的收件口记、叫假的模型

SHORT = "import gate, json, sys, time; gate.UNTIL = time.monotonic() + 1; gate.main(gate.storable(json.load(sys.stdin)))"      # 钩子里只等 1 秒的关卡：量等的时候用；要等到答案的把 short 关掉，机器忙的时候一秒不够
CLICK = {"ref": "e1"}


class Quick(Run):
    short = False

    def gate(self, event: str, **more) -> subprocess.CompletedProcess:
        if not self.short:
            return super().gate(event, **more)
        return subprocess.run([sys.executable, "-c", SHORT], cwd=ERRAND, env=self.env, text=True, capture_output=True, input=self.call(event, **more))

    @staticmethod
    def call(event: str, **more) -> str:
        return json.dumps({"hook_event_name": event, "session_id": "s", "prompt_id": "s########0", "cwd": str(ERRAND), **more})

    def start(self, event: str, **more) -> subprocess.Popen:
        """起一个关卡，不等它。和 Qwen Code 一样自己一组。"""
        (self.d / "state.json").write_text(json.dumps(self.state))
        p = subprocess.Popen([sys.executable, "gate.py"], cwd=ERRAND, env=self.env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        p.stdin.write(self.call(event, **more))
        p.stdin.close()
        return p


@pytest.fixture
def run(tmp_path: Path) -> Quick:
    r = Quick(tmp_path)
    r.put("e1", "button", "提交预约", form=POST).put("e2", "button", "取消预约", form=POST)
    r.short = True
    return r


@pytest.fixture
def busy():
    """模型前面有人：放行（set）以前不回话。"""
    go = threading.Event()
    Model.answer = lambda text: (go.wait(60), Model.plain(text))[1]
    yield go
    go.set()


def until(true, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "没等到"
        time.sleep(0.05)


def steps() -> list[tuple[str, str]]:
    return [(r["payload"]["do"], r["payload"]["state"]) for r in Inbox.got if r["kind"] == "errand.step"]


# ───────────── 没等到答案 ─────────────

def test_a_step_waits_for_its_answer(run: Quick, busy) -> None:
    """没等到：这一步没做、不算拦下，没有号，不记总账；原样再来还是那一问，不重问；答案到了才放。"""
    for _ in range(2):
        say, why = run.pre("click", CLICK)
        row = run.rows("gate.jsonl")[-1]
        assert say == "deny" and why.startswith("等一下：") and "不是拦你" in why and "原样再来一次" in why and row["wait"] and "pass" not in row
    assert len(Model.prompts) == 1 and steps() == []
    busy.set()
    until(lambda: run.rows("judged.jsonl"))
    assert run.pre("click", CLICK)[0] == "allow" and "pass" in run.given and len(Model.prompts) == 1 and steps() == [("click", "doing")]


def test_trying_again_never_stands_in_for_the_answer(run: Quick, busy) -> None:
    """再来几次都不当答过了；答的是他不让，就不做。"""
    Model.brake = {"he": "held", "quote": "旅游签证"}
    assert [run.pre("click", CLICK)[1][:4] for _ in range(4)] == ["等一下："] * 4
    busy.set()
    until(lambda: run.rows("judged.jsonl"))
    assert run.pre("click", CLICK)[1].startswith("没做：用户说了「旅游签证」")


def test_the_hook_is_killed_while_it_waits(run: Quick, busy) -> None:
    """钩子到点整组被杀：那一问在外面接着问，答案存下来，下次来就有。"""
    p = run.start("PreToolUse", tool_name="mcp__errand__click", tool_input=CLICK, tool_use_id="t90")
    until(lambda: Model.prompts)
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    assert run.rows("gate.jsonl") == []
    busy.set()
    until(lambda: run.rows("judged.jsonl"))
    assert run.pre("click", CLICK)[0] == "allow" and len(Model.prompts) == 1


def test_killed_between_the_ledger_and_the_pass(run: Quick) -> None:
    """记进了总账、号还没写下来就被杀了：这一步没做，他说下一句的时候照实补一版。"""
    run.short = False
    assert run.pre("click", CLICK)[0] == "allow"
    (run.d / "gate.jsonl").write_text("")
    run.hook("UserPromptSubmit", prompt="好了吗", submitted_prompt="好了吗", prompt_id="s########1")
    last = [r["payload"] for r in Inbox.got if r["kind"] == "errand.step"][-1]
    assert last["state"] == "failed" and "没有做" in last["error"] and last["on"] == "提交预约"


def test_he_speaks_while_a_step_waits(run: Quick, busy) -> None:
    """等着的时候他说了「先别交」：照他以前的话问的那一问关掉，它的答案放不了行；重新照现在的话问。"""
    assert run.pre("click", CLICK)[1].startswith("等一下：")
    run.hook("UserPromptSubmit", prompt="先别交", submitted_prompt="先别交", prompt_id="s########1")
    Model.brake = {"he": "held", "quote": "先别交"}
    busy.set()
    until(lambda: run.pre("click", CLICK)[1].startswith("没做：用户说了「先别交」"))
    asked = [p for p in Model.prompts if "助手马上要做的：" in p]
    assert len(asked) == 2 and "先别交" not in asked[0] and "先别交" in asked[1] and [r["what"] for r in run.rows("judged.jsonl")].count("act") == 1


@pytest.mark.parametrize("how", ["断了", "答得不对"])
def test_a_failure_is_asked_again(run: Quick, how: str) -> None:
    """真断了、答得不成样子：说清楚，再来就重新问；不当成还在等，也不放行。"""
    run.short, Model.down, Model.answer = False, how == "断了", (lambda text: "嗯") if how != "断了" else None
    for _ in range(2):
        say, why = run.pre("click", CLICK)
        assert say == "deny" and why.startswith("没做：") and "没答上来" in why and ("ModelUnavailable" if how == "断了" else "BadAnswer") in why
    assert len(run.rows("judged.jsonl")) == 2 and all("answer" not in r for r in run.rows("judged.jsonl"))
    Model.down, Model.answer = False, None
    assert run.pre("click", CLICK)[0] == "allow"


def test_the_same_question_is_asked_once(run: Quick) -> None:
    """同样的问题不问第二遍；提示词差一个字、版本变了、问的是另一样，再问。"""
    code = "import asking, json, sys; print(json.dumps([asking.answered(*q, 9, {}, 20) for q in json.load(sys.stdin)]))"

    def ask(*qs: tuple) -> list:
        p = subprocess.run([sys.executable, "-c", code], cwd=ERRAND, env=run.env, text=True, capture_output=True, input=json.dumps(qs))
        assert p.returncode == 0, p.stderr
        return [x["n"] for x in json.loads(p.stdout)]
    Model.answer = lambda text: {"n": len(Model.prompts)}
    assert ask(("a", "1", "问"), ("a", "1", "问"), ("a", "1", "问？"), ("a", "2", "问"), ("b", "1", "问")) == [1, 1, 2, 3, 4] and ask(("a", "1", "问")) == [1]
    assert [r["model"] for r in run.rows("judged.jsonl")] == [LOCAL] * 4


def test_the_model_in_use_is_read_for_every_question(run: Quick, tmp_path: Path) -> None:
    """用哪个型号，每一问发以前现看。读不出来是哪个：什么都不问，这一步不做，叫它把怎么办告诉用户，不叫它再试；重新定了，照新的问，记下的是真答了的那个。"""
    run.short, choice = False, tmp_path / "model-choice.json"
    run.env["LOCAL_HELPER_MODEL_CHOICE"] = str(choice)
    choice.write_text("{")
    say, why = run.pre("click", CLICK)
    assert say == "deny" and "用 local-helper model use 型号 重新定" in why and "不要再试" in why and "把这句话告诉用户" in why and Model.prompts == [] and [r["failed"] for r in run.rows("judged.jsonl")] == ["ModelChoiceUnreadable"]
    choice.write_text(json.dumps({"model": MISTRAL}))
    assert run.pre("click", CLICK)[0] == "allow" and len(Model.prompts) == 1 and run.rows("judged.jsonl")[-1]["model"] == MISTRAL


def test_nothing_is_left_asking_when_it_is_over(run: Quick, busy) -> None:
    """办完了：还在问的那个进程关掉，文件夹收得干净。"""
    assert run.pre("click", CLICK)[1].startswith("等一下：")
    pid = int(next(run.d.glob("ask-*")).read_text())
    run.hook("SessionEnd", reason="exit")
    assert not run.d.exists()
    until(lambda: subprocess.run(["/bin/ps", "-p", str(pid)], capture_output=True).returncode)


# ───────────── 他说的话先记下 ─────────────

SECRET = "登录的密码是 Mango!tree88"


def test_his_words_are_written_down_before_any_question(run: Quick) -> None:
    """他说的一句里有密码，要问模型才认得准，模型忙着：这一句当场就记下了。钩子被杀了也在。认出密码以前不写总账。"""
    go = threading.Event()
    Model.told = [{"value": "Mango!tree88", "which": "now", "site": ""}]
    real, Model.do_POST = Model.do_POST, lambda self: (go.wait(60), real(self))
    try:
        p = run.start("UserPromptSubmit", prompt=f"停。{SECRET}", submitted_prompt=f"停。{SECRET}", prompt_id="s########1")
        until(lambda: len(run.heard()) == 2)
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        assert run.heard()[-1]["text"] == f"停。{SECRET}" and "Mango" not in str(Inbox.got) + (run.d / "ledger.jsonl").read_text()
        say, why = run.pre("click", CLICK)
        assert say == "deny" and why.startswith("等一下：")                       # 还没看完他这一句：先不动手
    finally:
        go.set()
        Model.do_POST = real
    until(lambda: not run.pre("click", CLICK)[1].startswith("等一下："))
    assert "你还没看到" in run.rows("gate.jsonl")[-1]["why"] and [r["payload"]["said"] for r in Inbox.got if r["kind"] == "errand.said"][-1] == "停。登录的密码是 〔密码〕"
    run.short, Model.brake = False, {"he": "held", "quote": "停"}
    assert run.pre("click", CLICK)[1].startswith("没做：用户说了「停」") and "Mango" not in str(Inbox.got)


def test_a_long_look_at_his_words_does_not_hold_them_back(run: Quick) -> None:
    """钩子里没等到：他这句话照样马上给模型；看完以前动手的都等，看完了才记总账、才放。"""
    go = threading.Event()
    real, Model.do_POST = Model.do_POST, lambda self: (go.wait(60), real(self))
    try:
        assert "decision" not in run.hook("UserPromptSubmit", prompt=SECRET, submitted_prompt=SECRET, prompt_id="s########1")
        assert run.pre("click", CLICK)[1].startswith("等一下：") and run.pre("look", {})[0] == "allow"
    finally:
        go.set()
        Model.do_POST = real
    until(lambda: run.pre("click", CLICK)[0] == "allow")
    assert "raw" not in run.heard()[-1] and not (run.d / "unseen.jsonl").exists()


def test_a_check_waits_until_his_words_are_looked_through(run: Quick) -> None:
    """他刚说的一句里有密码，还没认出来，它就叫 check：先等认完，再拆他的话。拆出来的引着他的原话，进总账以前密码已经抹掉。"""
    go = threading.Event()
    Model.told = [{"value": "Mango!tree88", "which": "now", "site": ""}]
    Model.answer = lambda text: Model.plain(text) | ({"form_said": SECRET, "submit_said": SECRET} if "拆成几条要求" in text else {})
    real, Model.do_POST = Model.do_POST, lambda self: (go.wait(60), real(self))
    try:
        run.hook("UserPromptSubmit", prompt=SECRET, submitted_prompt=SECRET, prompt_id="s########1")
        assert "raw" in run.heard()[-1]
        threading.Timer(3, go.set).start()
        run.check("登录好了。", prompt_id="s########1")
    finally:
        go.set()
        Model.do_POST = real
    assert "raw" not in run.heard()[-1] and Model.prompts
    needs = [r["payload"] for r in Inbox.got if r["kind"] == "errand.needs"]
    assert needs and "Mango" not in str(Inbox.got) + (run.d / "ledger.jsonl").read_text()


# ───────────── 没有号，什么都不做 ─────────────

LOOKS = {"look", "scroll", "find", "output", "check"}                # 只是看的
ACTS = {"open": {"url": f"https://{SITE}/"}, "fill": {"ref": "e1", "value": "1", "basis": "said", "source": "1"}, "click": CLICK, "press": {"ref": "e1", "key": "Enter"}, "upload": {"ref": "e1", "path": "/etc/hosts"},
        "password": {"ref": "e1", "account": "a"}, "answer": {"ok": True}, "run": {"command": "touch ran", "why": "试"}, "ask_expert": {"question": "问"}}


@pytest.fixture
def tools(run: Quick, home: Path):  # noqa: F811
    """真的工具进程，和关卡用同一个文件夹。返回叫工具的函数。"""
    p = subprocess.Popen([NODE, "browser.mjs"], cwd=ERRAND, env={**run.env, "HOME": str(home), "LOCAL_HELPER_AGY": "/nowhere/agy"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(method: str, params: dict) -> dict:
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())["result"]
    ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert {t["name"] for t in ask("tools/list", {})["tools"]} == LOOKS | ACTS.keys()          # 多了一样工具：先想它动不动手
    yield lambda name, args: ask("tools/call", {"name": name, "arguments": args})["content"][0]["text"]
    p.stdin.close()
    p.wait(20)


def refused(tools, *passes) -> None:
    for name, args in ACTS.items():
        for given in ({}, *({"pass": x} for x in passes)):
            said = tools(name, args | given)
            assert said.startswith("没做：关卡"), (name, given, said)


def test_no_tool_acts_without_the_gate(run: Quick, tools, home: Path, busy) -> None:  # noqa: F811
    """Qwen Code 的钩子断了，工具照样会叫。关卡还在等、被杀了、来晚了：会动手的每一样都不做。来晚的那个号，别的一次用不上。"""
    refused(tools, "x", "")                                              # 关卡没起来
    asks = dict(tool_name="mcp__errand__run", tool_input=ACTS["run"], tool_use_id="t90")
    p = run.start("PreToolUse", **asks)
    until(lambda: Model.prompts)
    refused(tools, "x")                                                  # 还在等
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    refused(tools, "x")                                                  # 被杀了
    p = run.start("PreToolUse", **asks | {"tool_use_id": "t91"})
    time.sleep(1)
    refused(tools)                                                       # Qwen Code 不等了，工具已经叫过、没做
    busy.set()
    assert '"updatedInput"' in p.communicate()[0]                        # 关卡这时才答完：放行、给了号，没人听见
    late = run.rows("gate.jsonl")[-1]
    assert late["decision"] == "allow" and late["pass"]
    refused(tools)                                                       # 后来的几次，参数一样的也没有号
    for name, args in ACTS.items():                                      # 就算拿到了那个号，也只管那一件
        if name != "run":
            assert tools(name, args | {"pass": late["pass"]}).startswith("没做：关卡")
    assert tools("run", ACTS["run"] | {"command": "touch other", "pass": late["pass"]}).startswith("没做：关卡") and not [*home.glob("ran"), *home.glob("other")]
    assert run.pre("run", ACTS["run"])[0] == "allow" and run.given["pass"] != late["pass"]          # 再来一次：关卡重新看过，给新的号
    assert tools("run", run.given).startswith("做了：") and (home / "ran").exists() and "已经用过了" in tools("run", run.given)


def test_reading_its_books_is_refused_twice(run: Quick) -> None:
    """自带的读文件没有号：做以前的钩子断了，Qwen Code 接着叫 PermissionRequest 钩子，那里也不许读记账的文件夹（号、密码在里面）。"""
    for path, allowed in ((run.d / "gate.jsonl", False), (run.d / "secrets.json", False), (Path("/tmp/a.txt"), True)):
        out = run.hook("PermissionRequest", tool_name="read_file", tool_input={"file_path": str(path)})
        assert bool(out) is allowed
