"""Small example caller, with no dependencies on a model, a tool inventory or a task domain."""
from __future__ import annotations

from dataclasses import asdict
from time import time
from uuid import uuid4

from .contracts import Conflict


class Runner:
    """The caller chooses each move. Checkpoints contain handles, never grants, inputs or result bodies.

    Keep the checkpoint in trusted host state. A resumed caller must supply any missing arguments
    for a waiting operation. Its original identifier and the host's argument hash still apply.
    """

    def __init__(self, client, decide=None, *, steps=8, timeout=600, checkpoint=None,
                 assistant=None, context=None):
        if decide is None:
            from .agent import Decisions
            if assistant is None or context is None:
                raise ValueError("A model-backed caller needs an assistant and task context")
            decide = Decisions(assistant, context)
        self.client, self.decide = client, decide
        saved = checkpoint or {}
        self.remaining = min(steps, saved.get("remaining", steps))
        self.deadline = min(time() + timeout, saved.get("deadline", float("inf")))
        self.pending = saved.get("pending")
        self.closed = saved.get("closed")
        self.history = list(saved.get("receipts", []))
        self.args = None
        self.active_name = self.history[-1]["name"] if self.pending else None

    def checkpoint(self):
        handles = [dict(name=r["name"], operation_id=r["operation_id"]) for r in self.history]
        if self.pending and (not handles or handles[-1]["operation_id"] != self.pending):
            handles.append(dict(name=self.active_name, operation_id=self.pending))
        return dict(pending=self.pending, remaining=self.remaining, deadline=self.deadline,
                    closed=self.closed, receipts=handles)

    def _result(self, state, text=""):
        if state in ("finished", "answer", "cancelled", "timeout", "limit"):
            self.closed = state
        return dict(state=state, text=text, receipts=list(self.history))

    def _observe(self, name, result):
        item = dict(name=name, **asdict(result))
        if self.history and self.history[-1]["operation_id"] == result.operation_id:
            self.history[-1] = item
        else:
            self.history.append(item)
        if result.state in ("waiting", "running", "dispatched", "partial", "unknown"):
            self.pending = result.operation_id
            return self._result(result.state)
        self.pending = self.args = None
        if result.state == "cancelled":
            return self._result("cancelled")

    def cancel(self):
        # Cancellation never needs to redisplay data from a previous result.
        self.history = self.checkpoint()["receipts"]
        if self.pending:
            state = self._observe(self.active_name, self.client.cancel(self.pending))
            if state:
                return state
        return self._result(self.closed or "cancelled")

    def run(self, reply=None):
        if self.closed:
            return dict(state=self.closed, text="", receipts=self.checkpoint()["receipts"])
        # Never redisclose an old body on a new run. Only authorized recovery evidence is replayed.
        self.history = [dict(name=r["name"], **asdict(self.client.result(r["operation_id"])))
                        for r in self.history]
        if self.pending:
            last = self.history[-1]
            if last["state"] in ("dispatched", "running", "partial", "unknown", "cancelled"):
                return self._result(last["state"])
            if last["state"] != "waiting":
                self.pending = self.args = None
        try:
            tools = self.client.list_tools()
        except Conflict as error:
            return self._result("failed", error.result.code)
        while True:
            if time() >= self.deadline:
                return self._result("timeout")
            if self.remaining <= 0:
                return self._result("limit")
            self.remaining -= 1
            if self.pending and self.args is not None:
                step = dict(action="call", name=self.history[-1]["name"], args=self.args)
            else:
                step = self.decide(dict(tools=tools, history=list(self.history), reply=reply, pending=self.pending))
                reply = None
            if self.closed:
                return self._result(self.closed)
            if time() >= self.deadline:
                return self._result("timeout")
            action = step["action"]
            if action == "cancel":
                return self.cancel()
            if action == "call":
                name, args = step["name"], step["args"]
                # Assign an operation number before the transport can lose its response.
                resuming = self.pending is not None
                if resuming and name != self.active_name:
                    return self._result("waiting", "operation_conflict")
                if not resuming:
                    self.active_name = name
                    self.pending = str(uuid4())
                self.args = args
                try:
                    receipt = self.client.call(name, args, self.pending, timeout=min(1800, self.deadline - time()))
                except (OSError, TimeoutError):
                    receipt = self.client.status(self.pending)
                if resuming and receipt.code == "operation_conflict":
                    # A resumed proposal differs from the one under review. Keep the original handle.
                    self.args = None
                    return self._result("waiting", receipt.code)
                result = self._observe(name, receipt)
                if result:
                    return result
            elif self.pending:
                return self._result("waiting")
            elif action == "describe":
                try:
                    reply = self.client.describe_tool(step["name"])
                except Conflict as error:
                    reply = dict(code=error.result.code)
            elif action in ("answer", "question", "finish"):
                return self._result("finished" if action == "finish" else action, step.get("text", ""))
            else:
                return self._result("failed", "invalid_action")
