"""Run ./do on a PTY with a stand-alone, no-model host. Browser and inbox are both local doubles."""
import json
import os
import pty
import shutil
import subprocess
import sys

import pytest
from test_errand import ERRAND, NODE, ROOT, Inbox, Model, empty, inbox  # noqa: F401
from test_errand_authorization import DOM, URL, browser  # noqa: F401

HOST = r'''
import json, os, subprocess, sys
from pathlib import Path
run = Path(os.environ["ERRAND_RUN"])
root = Path.cwd().parent
receipt = Path(os.environ["MOCK_RESULT"])
node = subprocess.Popen([os.environ["NODE"], "--input-type=module", "-e", os.environ["DOM"]],
                        text=True, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
url = sys.argv[1]

def send(event, **fields):
    packet = {"version": 1, "event": event, "session": "job", "turn": 0, **fields}
    cmd = [sys.executable, os.environ["ERRAND_BRIDGE"]]
    result = subprocess.run(cmd, text=True, input=json.dumps(packet), capture_output=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)

def act(tool, args):
    node.stdin.write(json.dumps(dict(tool=tool, args=args))+"\n")
    node.stdin.flush()
    return json.loads(node.stdout.readline())

def proposed(i, tool, args):
    packet = dict(id=str(i), tool=tool, input=args)
    request = send("propose", **packet)
    return packet, request

def done(packet, response):
    assert response["decision"] == "allow"
    result = act(packet["tool"], response["dispatch"])
    send("complete", text=result["result"], **packet)

assert os.path.isfile(os.environ["ERRAND_MCP_CONFIG"])
assert run.name.rsplit("-", 1)[-1] == str(os.getpid())
assert run.stat().st_mode & 0o777 == 0o700
assert not (run / "qwen-code.json").exists()
assert not os.getenv("QWEN_RUNTIME_DIR") and os.environ["NO_PROXY"] == "*"
assert not os.getenv("HTTP_PROXY")
assert (run / "opening.txt").read_text() == " ".join(sys.argv[1:])
send("prompt", text=(run / "opening.txt").read_text())
done(*proposed(1, "open", {"url": url}))
inspection = send("prompt", text=":inspect-controls")
assert inspection["decision"] == "block"
assign = inspection["reason"].splitlines()[-1] + " e2=entry e4=change e6=manual"
bound = send("prompt", text=assign)
assert bound["decision"] == "block" and "已标记 3 个控件" in bound["reason"]
done(*proposed(2, "fill", {"ref":"e2", "basis":"said", "value":"青岛", "source":"青岛"}))
for n, bad in enumerate([{"ref":"e6"}, {"ref":"e4", "approved":True}], 3):
    _, result = proposed(n, "click", bad)
    assert result["decision"] == "deny" and "dispatch" not in result
paused = send("prompt", text=":pause-submit", turn=1)
assert paused["decision"] == "block"
resume = paused["reason"].splitlines()[-1]
send("prompt", text="地址改好了", turn=2)
for n, tool, args in [(6,"click",{"ref":"e4"}),(7,"resume_submission",{}),(8,"open",{"url":"file:///tmp/untrusted"})]:
    _, denied = proposed(n, tool, args)
    assert denied["decision"] == "deny" and "dispatch" not in denied
assert send("prompt", text=resume, turn=3)["decision"] == "block"
ticket, pending = proposed(5, "click", {"ref":"e4"})
assert pending["decision"] == "ask" and "青岛" in pending["reason"]
assert "error" in act("click", {"ref":"e4"})
for name in ("state.json", "gate.jsonl", "ledger.jsonl"):
    assert pending["dispatch"]["_dispatch"] not in (run / name).read_text()
if os.environ["CHOICE"] == "approve":
    result = act("click", pending["dispatch"])
    send("complete", text=result["result"], **ticket)
else:
    send("decline", **ticket)
replay = act("click", pending["dispatch"])
assert "error" in replay
outcome = send("stop")
assert outcome["message"] and "办完了。" not in outcome["message"]
receipt.write_text(json.dumps(dict(calls=replay["calls"], review=pending["reason"], answer=outcome["message"])))
node.stdin.close()
assert node.wait(5) == 0
send("end", reason="done")
assert not run.exists()
'''


@pytest.mark.parametrize("choice", ["approve", "decline"])
def test_host_bridge_uses_same_consent_and_actual_browser_tools(tmp_path, browser, choice):  # noqa: F811
    project = tmp_path / "project"
    shutil.copytree(ERRAND, project / "errand", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "do", project / "do")
    (project / "local_helper").symlink_to(ROOT / "local_helper")
    (project / ".venv").symlink_to(ROOT / ".venv")
    sentinel = tmp_path / "qwen"
    sentinel.write_text("#!/bin/sh\ntouch \"$QWEN_CALLED\"\n")
    sentinel.chmod(0o755)
    host = tmp_path / "test-host"
    host.write_text("#!" + sys.executable + "\n" + HOST)
    host.chmod(0o755)
    receipt = tmp_path / "receipt.json"
    qwen_called = tmp_path / "qwen.called"
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin",
           "QWEN_CALLED": str(qwen_called), "LOCAL_HELPER_ERRAND_HOST": str(host),
           "DOM": DOM, "NODE": NODE, "CHOICE": choice, "HTTP_PROXY": "http://127.0.0.1:9",
           "MOCK_RESULT": str(receipt)}
    a, b = pty.openpty()
    try:
        proc = subprocess.run([project / "do", URL, "城市填青岛"], stdin=b, stdout=b,
                              stderr=subprocess.PIPE, text=True, env=env, timeout=45)
        assert proc.returncode == 0, proc.stderr
        assert not qwen_called.exists() and receipt.exists()
    finally:
        os.close(a)
        os.close(b)
    got = json.loads(receipt.read_text())
    assert "青岛" in got["review"] and "办完了。" not in got["answer"]
    assert got["calls"] == [["open", URL], ["fill", "e2", "青岛"]] + (
        [["click", "e4"], ["post", URL + "/finish", "", "青岛"]] if choice == "approve" else [])
    decisions = [r["payload"]["state"] for r in Inbox.got if r["ext_id"].endswith("/5") and r["kind"] == "errand.step"]
    assert decisions == ["asking", "done" if choice == "approve" else "refused"]
    assert all(r["payload"]["model"] == "host:test-host" and r["payload"]["prompt"] == "host-v1"
               for r in Inbox.got if r["kind"] == "errand.step")
    assert not Model.prompts


def test_do_gives_the_tool_only_when_configured() -> None:
    """./do：配了才有那一条提示词；没配的和以前一个字不差。"""
    prompt = (ERRAND / "prompt.md").read_text()
    rule = next(x for x in prompt.splitlines() if x.startswith("〔ask_expert〕"))
    line = next(x for x in (ERRAND / "qwen-host.sh").read_text().splitlines() if "--system-prompt" in x)
    cmd = line.split('"$(')[1].removesuffix(")")
    run = lambda agy: subprocess.run(["sh", "-c", cmd], cwd=ERRAND, env={**os.environ, "LOCAL_HELPER_AGY": agy}, capture_output=True, text=True, check=True).stdout      # noqa: E731
    assert run("") == prompt.replace(rule + "\n", "") and run("/x/agy") == prompt.replace("〔ask_expert〕", "")
    assert "ask_expert" not in run("") and "pause_submission" in run("") and "keep_empty" in run("")


@pytest.mark.parametrize("bad", ["host --approve-all", "/nonexistent-host", "/tmp"])
def test_unusable_host_never_falls_back_to_qwen(tmp_path, bad):
    (tmp_path / "errand").mkdir()
    shutil.copy(ROOT / "do", tmp_path / "do")
    a, b = pty.openpty()
    try:
        env = {"PATH": "/usr/bin:/bin", "LOCAL_HELPER_ERRAND_HOST": bad}
        proc = subprocess.run([tmp_path / "do", URL], stdin=b, stdout=b, env=env, text=True, stderr=subprocess.PIPE)
        assert proc.returncode == 2 and "宿主" in proc.stderr and not (tmp_path / "data").exists()
    finally:
        os.close(a)
        os.close(b)


@pytest.mark.parametrize("tool", ["open", "mcp__local-helper__open", "mcp__errand__about_me", "mcp__other__look"])
def test_qwen_adapter_must_not_treat_wrong_server_as_a_registered_tool(tmp_path, tool):
    from test_errand import Run
    result = Run(tmp_path).hook("PreToolUse", tool_name=tool, tool_input={"url": URL}, tool_use_id="t")
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "updatedInput" not in result["hookSpecificOutput"]
