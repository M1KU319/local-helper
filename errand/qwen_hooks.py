"""Translate Qwen Code stdin hooks to the same v1 events used by other trusted hosts."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import gate

PASTE = re.compile(r"\[Pasted Content \d+ chars\](?: #\d+)?")
TOOLS = {"mcp__errand__" + t: t for t in (*gate.dispatch.INPUTS, "look")}
TOOLS.update({"mcp__local-helper__" + t: t for t in ("about_me", "my_habits")})


def pasted(typed: str, prompt: str) -> str:
    """Qwen places long pasted content in the expanded prompt, not in submitted_prompt."""
    blocks = [b.replace("\\\\", "\\") for b in re.findall(r"<clipboard-paste>\n(.*?)\n</clipboard-paste>", prompt, re.S)]
    return PASTE.sub(lambda m: blocks.pop(0) if blocks else m[0], typed)


def hook(d: dict) -> dict:
    prompt_id = d.get("prompt_id", "")
    turn = int(prompt_id.rsplit("#", 1)[1]) if "#" in prompt_id else None
    base = dict(version=1, session=d["session_id"], turn=turn)
    event = d["hook_event_name"]
    if event == "UserPromptSubmit":
        submitted = d.get("submitted_prompt")
        typed = submitted or (d["prompt"] if turn == 0 and d["prompt"].strip() == (gate.RUN / "opening.txt").read_text().strip() else None)
        response = gate.handle(dict(base, event="prompt", typed=typed, text=pasted(typed, d["prompt"]) if typed else None, submitted=submitted))
        return response
    if event == "Stop":
        result = gate.handle(dict(base, event="stop"), review=True)
        return {"systemMessage": result["message"]} if result.get("message") else {}
    if event == "SessionEnd":
        if d.get("reason") != "clear":
            gate.handle(dict(base, event="end", reason=d.get("reason")))
        return {}
    name = d["tool_name"]
    # A bare or foreign tool name must not alias an authorized MCP operation.
    request = dict(base, tool=TOOLS.get(name, "unsupported:" + name), input=d["tool_input"], id=d["tool_use_id"])
    output = {"hookEventName": event}
    if event == "PreToolUse":
        profile = "errand-" + hashlib.sha256(Path(__file__).with_name("prompt.md").read_bytes()).hexdigest()[:8]
        result = gate.handle(dict(request, event="propose", profile=profile))
        if "dispatch" in result:
            output["updatedInput"] = result["dispatch"]
        if result["decision"] != "allow":
            output.update(permissionDecision=result["decision"], permissionDecisionReason=result["reason"])
    elif event == "PostToolUse":
        text = "".join(p["text"] for p in d["tool_response"]["llmContent"])
        result = gate.handle(dict(request, event="complete", text=text))
        if result.get("message"):
            output["additionalContext"] = result["message"]
    elif event == "PostToolUseFailure":
        gate.handle(dict(request, event="failed", error=d["error"]))
    else:
        raise ValueError("未知宿主事件")
    return {"hookSpecificOutput": output} if len(output) > 1 else {}


if __name__ == "__main__":
    if response := hook(json.load(sys.stdin)):
        print(json.dumps(response, ensure_ascii=False))
