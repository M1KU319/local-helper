"""Task-scoped submission controls. Only a distinct, host-authored control can release a hold."""
from __future__ import annotations

import fcntl
import json
import secrets
from pathlib import Path

STATE = "submission.json"


def current(run: Path) -> dict:
    path = run / STATE
    if not path.exists():
        return {}
    state = json.loads(path.read_text())
    if state["task"] != run.name or state["operation"] != "submit" or type(state["paused"]) is not bool:
        raise ValueError("无法核验任务的暂停记录。")
    return state


def held(run: Path) -> bool:
    return current(run).get("paused", False)


def command(state: dict) -> str:
    return ":resume-submit " + state["id"]


def notice(run: Path) -> str:
    state = current(run)
    if not state.get("paused"):
        return ""
    return "本任务已暂停提交。可以继续填写。要恢复，请在终端单独输入下行命令，随后仍需确认提交。\n" + command(state)


def change(run: Path, *, source: str, submitted_prompt: str | None = None) -> dict | None:
    """The Agent and review can only pause. Accept exact controls on the host input channel only."""
    with (run / "submission.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = current(run)
        session = json.loads((run / "turn.json").read_text())["session"]
        if source == "host":
            if submitted_prompt == ":pause-submit":
                pause = True
            elif old.get("paused") and old["session"] == session and submitted_prompt == command(old):
                pause = False
            elif old.get("paused") and old["session"] != session:
                # The restriction follows the task. A new host session gets its own control.
                pause, source = True, "restart"
            else:
                return None
        elif source in ("agent", "review"):
            pause = True
        else:
            raise ValueError("无法核验暂停来源。")
        if pause and old.get("paused") and old["session"] == session:
            return old
        state = dict(task=run.name, session=session, operation="submit", paused=pause, source=source, id=secrets.token_hex(6))
        tmp = run / "submission.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(run / STATE)
        return state
