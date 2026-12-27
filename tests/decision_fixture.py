"""Turn synthetic case data into individual model proposals. No tool implementation here."""
from __future__ import annotations

from copy import deepcopy
import json


def call(name, args, **fields):
    return dict(action="call", name=name, args=args, **fields)


def terminal(action="answer", **fields):
    return dict(action=action, **fields)


def selection(case):
    return {"answer_ids": case["answer_ids"]} if case.get("answer_ids") is not None else {}


def apply(batch):
    return call("changes.apply", {"actions": batch["actions"]}, **selection(batch))


def packet(prompt):
    return json.loads(prompt.rsplit("\n", 1)[-1])


class Script:
    """A per-message queue of proposals, never of results.

    Every item requires its own real request. A retry or read hands the exact
    request back to the case callback. It alone can select a new page or target.
    """

    def __init__(self):
        self.pending = {}

    def next(self, view, case, search, attempts):
        # The real HTTP mock can place each request on a different thread.
        key = view.get("source") or (view.get("now"), view.get("user"))
        pending = self.pending.pop(key, [])
        steps = view["steps"]
        if pending and not attempts and steps and steps[-1]["code"] == "ok":
            if len(pending) > 1:
                self.pending[key] = pending[1:]
            return pending[0]
        if steps and steps[-1]["state"] == "failed" and not steps[-1]["retryable"]:
            return terminal("finish")
        data = case()
        # Preserve direct protocol responses, malformed responses and injected
        # errors verbatim. Never discard an unexpected field to make a test pass.
        if not isinstance(data, dict) or "actions" not in data or (
                data.keys() - {"actions", "read", "question", "supplement", "answer_ids"}):
            return data
        question = data.get("question")
        if data.get("read") is not None:
            if data["actions"] or question is not None or data.get("supplement") or selection(data):
                return data  # intentionally mixed request, rejected by the real validator
            return call("catalog.read", data["read"])
        proposals = []
        if data["actions"]:
            proposals.append(apply(data))
        if data["actions"] and not data.get("supplement"):
            proposals.append(terminal("question", text=question) if question is not None else terminal("finish"))
        else:
            proposals.append(call("personal.search", search))
            proposals.append(call("history.explain", {}))
            extra = {"clarification": question} if question is not None else {}
            proposals.append(terminal(**extra, **selection(data)))
        if len(proposals) > 1:
            self.pending[key] = deepcopy(proposals[1:])
        return proposals[0]


class Decisions:
    """Transport-side observations and an optional unmodified scripted decide(prompt)."""
    def __init__(self):
        self.decision = None
        self.decisions = []
        self.moves = []
        self.script = Script()

    def propose(self, prompt, case, search):
        if self.decision is not None:
            move = self.decision(prompt)
        else:
            data = packet(prompt)
            move = self.script.next(data["input"], case, search, data["attempts"])
        self.moves.append(deepcopy(move) if isinstance(move, dict) else move)
        return move
