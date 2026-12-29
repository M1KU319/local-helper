"""Bind a single authenticated conversation to the shared caller and its available capabilities.

The host owns the snapshot and checkpoints. Neither an Agent's proposed arguments nor
a tool result can supply an identity, a grant, a delivery acknowledgement or a version.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from typing import Literal

from .. import agent, gateway, local_tools
from ..contracts import HISTORY, CatalogRead, Conflict, Contract, LocalBatch, MailThreads, Result, Search
from ..model_types import BadAnswer
from ..reference import Runner
from ..tool_protocol import Receipt
from . import batches, consent, kernel, memory, receipts


class PersonalSearch(Search):
    """decision returns materials to the local caller. answer reserves them for the guarded answer path."""
    delivery: Literal["decision", "answer"] = "decision"


def batch_schema(policy):
    """Offer only configured local change types. Authorization is checked independently."""
    schema = LocalBatch.model_json_schema()
    field = schema["properties"]["actions"]
    refs = []
    for ref in field["items"]["anyOf"]:
        key = ref["$ref"].split("/")[-1]
        tool = schema["$defs"][key]["properties"]["tool"]
        allowed = [n for n in policy.tools if n in tool.get("enum", [tool.get("const")])]
        if not allowed:
            del schema["$defs"][key]
            continue
        if "enum" in tool:
            tool["enum"] = allowed
        descriptions = getattr(policy, "descriptions", {})
        notes = [descriptions[n] for n in allowed if n in descriptions]
        if notes:
            schema["$defs"][key]["description"] = "\n".join(notes)
        refs.append(ref)
    if refs:
        field["items"]["anyOf"] = refs
    else:
        field.update(items={}, maxItems=0)
    return schema


def catalog_schema():
    form = CatalogRead.model_json_schema()
    return dict(form["properties"]["read"], **{"$defs": form["$defs"]})


class Turn:
    def __init__(self, gw, rec, t_event, clock, since, look, abort, *, app=None, run=None):
        self.gw, self.rec, self.clock, self.look = gw, rec, clock, look
        self.abort, self.run, self.app = abort, run, app
        self.t_event, self.since = t_event, since
        self.user = run.message.prompt() if run else rec["question"]
        self.policy = p = gw.assistant.policy
        self.chain = batches.Chain()
        self.trace, self.steps = [], []
        self.offered = set()
        self.references = {}
        self.reads = self.calls = self.failures = self.flushed = 0
        self.page = self.pending = self.delivered = self.extra = None
        self.materials = None
        self.selection = self.explanation = self.problem = self.rejected = None
        self.closed = self.delegated = self.read_exhausted = False
        self.links = run.message.scope.receipts if run and run.message.scope else ()
        self.linked = []
        self.stamp = dict(model=gw.assistant.name, prompt=f"decide-{p.version}")
        for key in ("missing", "unread"):
            rec.setdefault(key, [])
        for key in ("prompts", "usage"):
            rec.setdefault(key, {})
        rec.update(steps=[], plan={}, found=[], found_total=0, local_materials="", seen=[], why=[], why_of=None)
        if not p.auto_followup:
            rec["auto_followup"] = False

        self.tools = {
            "personal.search": ("按指定关键词与日期检索本机资料", PersonalSearch.model_json_schema, self._search),
            "history.explain": ("核对本机处理过的事项及记录", Contract.model_json_schema, self._explain),
        }
        if run:
            self.snap = self._snapshot()
            self.tools.update({
                "catalog.read": ("按编号或分页读取提醒、记忆、历史和邮件目录", catalog_schema, self._read),
                "changes.apply": ("原子提交一组提醒与记忆操作", lambda: batch_schema(p), self._apply),
            })
            if app.services:
                try:
                    self.extra = app.services.client(app, run, gate=self._gate, outbound=self._outbound, since=since)
                except Conflict as denied:
                    # A disabled provider must not disable independent local tools.
                    self._check()
                    rec["provider_error"] = denied.result.code
            if self.links:
                if not self.extra:
                    raise gateway.AccessDenied("tool_unavailable")
                try:
                    with app.pool.connection() as conn:
                        self._gate(conn)
                        self.linked = self.extra.linked(app, conn, run, self.links, include=True)
                except Conflict as denied:
                    raise gateway.AccessDenied(denied.result.code) from None
                self.delegated = True
                rec.setdefault("stay", "source")
                self.snap.sources.add(consent.UNCLEAR)
            gw.assistant = replace(gw.assistant, guard=self.authorized)
        self.decide = agent.Decisions(gw.assistant, self.context, abort=abort, admit=self.admit, trace=self.trace)

    def _snapshot(self):
        p, previous = self.policy, self.delivered
        view = kernel.snapshot(self.app, self.run, min(self.gw.history_limit, HISTORY), p.memory,
                               previous=previous, mode=p.context_mode, initial_chars=p.initial_chars, answered=self.gw.answered)
        view.since = self.since
        if previous:
            view.versions = previous.versions | view.versions
            view.pages = dict(previous.pages)
            view.mail_reads = {k: v.copy() for k, v in previous.mail_reads.items()}
        return view

    def _gate(self, conn):
        self.run.abort.check()
        kernel.authorize(self.app, conn, self.run, self.since, self.snap.mail_reads)

    def _outbound(self, conn, to):
        here = self.run.conversation, self.run.turn
        if (self.rec.get("stay") or self.rec["unread"] or self.run.message.permissions["local_only"]
                or consent.held(conn, {0: self.snap.sources}, here)):
            raise Conflict("local_only", retryable=False)
        local_tools.outgoing(conn, self.gw.sources, to)           # everything the model was given may be in what it sends

    def _references(self, refs):
        """Earlier reads remain erasable even when the next search replaces the answer page."""
        for item in refs:
            kind, seq, stamp = consent.at(item)
            self.references[kind, seq, stamp] = dict(kind=kind, seq=seq, t=stamp)
        if self.references:
            self.rec["read_refs"] = list(self.references.values())

    def _check(self, *, deliver=False):
        if self.run:
            with self.app.pool.connection() as conn:
                self._gate(conn)
                if self.links:
                    self.extra.linked(self.app, conn, self.run, self.links)
                    if deliver and self.delivered is None:
                        self.app.services.consume(self.run.device_id, self.linked)
                elif self.delegated:
                    self.extra.recheck(conn)
                if deliver and self.delegated:
                    versions = self.extra.observed(conn)
                    if versions:
                        rows = conn.execute("SELECT seq,kind,t_event FROM records WHERE erased_by IS NULL"
                                            " AND seq=ANY(%s::bigint[])", (list(versions),)).fetchall()
                        if len(rows) != len(versions):
                            raise Conflict("erased", retryable=False)
                        self._references(map(consent.ref, rows))
        elif self.gw.assistant.guard:
            self.gw.assistant.guard()

    def authorized(self):
        try:
            self._check()
        except Conflict as denied:
            if denied.result.code == "erased":
                raise gateway.Erased(self.run.message_id) from None
            raise gateway.AccessDenied(denied.result.code) from None

    def admit(self):
        self._check(deliver=True)
        if self.pending:
            self.pending()
            if self.run and self.snap.mail_reads:
                self._references({"kind": src.kind, "seq": src.seq, "t": src.t}
                                 for src in self.snap.sources if isinstance(src, consent.Used)
                                 and any(src.seq in seen for seen in self.snap.mail_reads.values()))
            self.pending = None
        if self.run:
            self.delivered = self.snap

    def list_tools(self):
        tools = [dict(name=k, description=v[0]) for k, v in self.tools.items()]
        if self.extra:
            tools.extend(t for t in self.extra.list_tools() if t["name"] not in self.tools)
        self.offered = {t["name"] for t in tools}
        return tools

    def describe_tool(self, name):
        if name in self.tools:
            description, schema, _ = self.tools[name]
            return dict(name=name, description=description, input=schema())
        if self.extra:
            return self.extra.describe_tool(name)
        raise Conflict("tool_unavailable", name=name)

    def context(self, view):
        if self.run and self.delegated:              # what the tools returned goes to the model with everything else
            with self.app.pool.connection() as conn:
                self.gw.sources |= self.extra.sources(conn)
        data = self.snap.context if self.run else dict(
            user=self.user, now=self.t_event.isoformat(),
            history=gateway._history(self.look["done"], True, self.gw.history_limit))
        context = dict(data, tools=[t["name"] for t in view["tools"]], steps=self.steps)
        if self.linked:
            context["receipts"] = self.linked
        if self.rec.get("provider_error"):
            context["provider_error"] = self.rec["provider_error"]
        if view.get("reply") is not None:
            context["description"] = view["reply"]
        if self.page is not None:
            context["page"] = self.page
        if self.materials is not None:
            context["materials"] = self.materials
        return context

    def _search(self, args):
        selection = agent.validate(PersonalSearch, args)
        self.gw.search(self.user, self.t_event, self.rec, self.clock, abort=self.abort,
                       conversation=self.rec["conversation"], selection=selection, **self.look)
        self.materials = gateway.given(self.rec) if selection.delivery == "decision" else None
        if self.materials is not None:
            def deliver():
                self._references(self.rec["found"])
                if not self.run:
                    return
                with self.app.pool.connection() as conn:
                    self._gate(conn)
                    self.snap.sources |= consent.drawn(conn, self.rec["found"], self.since)
            self.pending = deliver
        return Result("ok", dict(count=self.rec["found_total"], delivery=selection.delivery))

    def _explain(self, args):
        agent.validate(Contract, args)
        history = gateway._history(self.look["done"], True, self.gw.history_limit)
        self.explanation = self.gw._asking(self.user, self.t_event, history, self.rec, self.abort, self.authorized)
        self.clock.mark("why")
        return Result("ok", dict(selected=bool(self.explanation)))

    def _read(self, args):
        request = agent.validate(CatalogRead, {"read": args}).read
        data, observe = kernel.query(self.app, self.run, self.snap, request)
        if isinstance(request, MailThreads):
            self.gw.sources.add(request.source)
        self.pending, result = agent.page(request, data, observe, self.policy.page_chars, self.trace[-1])
        self.page = data
        return result

    def _apply(self, args):
        self.rejected = None
        batch = agent.validate(LocalBatch, args)
        self.rejected = batch
        if self.delegated:
            # A derived local record must retain the conservative privacy boundary
            # of inputs that do not have a local, grant-replayable ledger source.
            self.snap.sources.add(consent.UNCLEAR)
        disabled = sorted({a.tool for a in batch.actions} - set(self.policy.tools))
        if disabled:
            raise Conflict("tool_unavailable", tools=disabled)
        result = self.app.commit_actions(self.run, self.snap, batch, self._audit(), self.stamp,
                                         chain=self.chain)
        self.flushed = len(self.trace)
        if result.code == "replayed":
            self.snap.sources |= consent.unpack(result.evidence.pop("seen", None))
            self.chain.outcome = result.evidence
            self.closed = True
        self.rejected = None
        return result

    def _audit(self):
        # Local transaction audit. Discovery and search are recorded separately from
        # ledger proposals. Delegated arguments never enter this stream.
        return [e for e in self.trace[self.flushed:] if not e.get("separate")]

    def _save(self, failure=None, question=None):
        snap = self.delivered or kernel.Snapshot(self.since, {}, set(), {"source": self.run.message_id}, set())
        result = kernel.execute(self.app, self.run, snap, LocalBatch(actions=[]), self._audit(), self.stamp,
                                chain=self.chain, failure=failure, rejected=self.rejected, question=question)
        self.flushed = len(self.trace)
        self.rejected = None
        if result.code == "replayed":
            snap.sources |= consent.unpack(result.evidence.pop("seen", None))
            self.chain.outcome = result.evidence
            self.closed = True

    def _recover(self, result):
        self.trace[-1]["result"] = asdict(result)
        if result.code == "erased":
            raise gateway.Erased(self.run.message_id)
        if self.run and result.code in {"stale", "conflicting_edits"}:
            self.snap = self._snapshot()
            target = result.evidence["target"]
            current = next((v["version"] for k in ("reminders", "memory")
                            for v in self.snap.context[k] if v["id"] == target), None)
            self.trace[-1]["refresh"] = dict(target=target, version=current)
        if result.retryable and self.failures < self.policy.retries:
            self.failures += 1
            return True
        return False

    def choose(self, view):
        if self.closed:
            return dict(action="finish")
        if self.calls >= self.policy.turn_steps:
            raise Conflict("turn_limit", retryable=False)
        while True:
            try:
                move = self.decide(view)
                if move.get("local_only"):
                    self.rec.setdefault("stay", "strategy")
                if "answer_ids" in move:
                    if not self.run:
                        raise Conflict("not_found", missing=move["answer_ids"])
                    self.selection = self.snap.selection(move["answer_ids"], self.policy.context_mode)
                if move.get("name") == "catalog.read" and move["action"] == "call":
                    if self.read_exhausted:
                        self.trace[-1].update(separate=True, result=asdict(Result("read_limit", {})))
                        return dict(action="finish")
                else:
                    self.calls += 1
                if move["action"] != "call":
                    self.trace[-1].update(separate=True, result=asdict(Result(move["action"], {})))
                return move
            except Conflict as error:
                failure = error.result
                if self.pending and failure.code == "context_limit":
                    if self.page is None:
                        self.materials = None
                    failure = Result(failure.code, dict(failure.evidence, narrow=True), True)
                if not self._recover(failure):
                    raise
            finally:
                self.rec["prompts"]["decide"] = self.stamp["prompt"]
                self.rec["usage"].setdefault("decide", []).append(self.trace[-1]["usage"])
                self.pending = self.page = None

    def _local(self, name, args, key):
        if name == "catalog.read":
            if self.reads >= self.policy.read_steps:
                self.read_exhausted = True
                raise Conflict("read_limit", retryable=False, limit=self.reads)
            self.reads += 1
        if self.run:
            self._check()
        result = self.tools[name][2](args)
        self.trace[-1]["result"] = asdict(result)
        if name == "changes.apply":
            return Receipt(key, "confirmed", result.code, dict(effects=result.evidence.get("effects", [])),
                           dict(batch=self.chain.count))
        return Receipt(key, "confirmed", result.code, {}, result.evidence.copy())

    def call(self, name, args, operation_id, timeout):
        event = self.trace[-1]
        local = name in self.tools
        self.in_flight = name
        if name == "changes.apply":
            self.rec["remind_check"] = dict(ran=True, correct=True, remember=True, because="agent")
        if name not in {"catalog.read", "changes.apply"}:
            event["separate"] = True
        try:
            if local:
                receipt = self._local(name, args, operation_id)
            elif self.extra:
                self.delegated = True
                receipt = self.extra.call(name, args, operation_id, timeout=timeout)
                event["result"] = asdict(Result(receipt.code, {}, receipt.retryable))
            else:
                raise Conflict("tool_unavailable", name=name)
        except Conflict as exc:
            result = exc.result
            retry = self._recover(result)
            evidence = dict(result.evidence)
            if name == "changes.apply":
                evidence["batch"] = self.chain.count + 1
            receipt = Receipt(operation_id, "failed", result.code, {}, evidence, retry)
            if self.run and not retry:
                self._save(result)
        # Only names from the host catalog may be copied into an operation index.
        summary = dict(name=name if name in self.offered else "unavailable",
                       state=receipt.state, code=receipt.code, operation_id=operation_id)
        item = dict(summary, name=name, data=receipt.data or {}, evidence=receipt.evidence, retryable=receipt.retryable)
        if name == "changes.apply":
            summary.update(batch=receipt.evidence["batch"], effects=item["data"].get("effects", []))
            self.snap = self._snapshot() if receipt.state == "confirmed" else self.snap
        if not local and self.extra:
            self.rec.setdefault("operations", []).append(summary.copy())
        self.rec["steps"].append(summary)
        self.steps.append(item)
        self.problem = None
        if local and receipt.state == "failed" and self.flushed < len(self.trace):
            self.problem = Result(receipt.code, receipt.evidence, receipt.retryable)
        return receipt

    def status(self, operation_id):
        # The signed ledger owns reconciliation of local effects on disconnection.
        if self.in_flight in self.tools or not self.extra:
            raise ConnectionError("local response interrupted")
        return self.extra.status(operation_id)

    def _note(self, final):
        state = final["state"]
        question = final["text"] if state == "question" else None
        if state == "answer":
            question = self.decide.last.clarification
            if final["text"]:
                self.rec.setdefault("stay", "strategy")
                self.rec["_direct"] = final["text"]
        # The provider's receipt already records the attempt. A provider refusal must
        # never manufacture a rejected reminder or an empty local write transaction.
        if self.run and (self.problem or question or self._audit() or (not self.delegated and not self.chain.outcome)):
            self._save(self.problem, question)
        outcome = self.chain.outcome
        effects = outcome.get("effects", [])
        lines = outcome.get("lines", ())
        receipt = memory.ban_notice(outcome.get("error"), effects) or receipts.heading(
            dict(outcome, supplement=state == "answer"))
        if self.delegated:
            self.rec["tools_local"] = bool(self.rec.get("stay"))
            self.rec.setdefault("stay", "source")
        if state in ("waiting", "running", "dispatched", "partial", "unknown"):
            receipt = receipts.pending(state)
        if state == "finished" and not receipt:
            receipt = receipts.completed(self.rec.get("operations", []))
        if state == "question":
            self.rec.setdefault("stay", "strategy")
        selection = self.selection
        if self.delivered and selection is None:
            selection = self.delivered.selection(None, self.policy.context_mode)
        if selection is not None:
            selection.update(e["id"] for e in effects)
        return gateway.Noted(text="\n".join(lines) or None,
                             sources=self.delivered.sources if self.delivered else set(),
                             ask=dict(said=question, agent=True, whole=state == "question") if question else None,
                             receipt=receipt, external=receipts.external(outcome),
                             itemized=len(lines) if outcome.get("itemized") else 0,
                             targets=[x.get("id") for x in outcome.get("items", ())],
                             selection=selection, effects=effects)

    def execute(self):
        p = self.policy
        runner = Runner(self, self.choose, steps=p.turn_steps + p.read_steps + p.retries, timeout=p.turn_timeout)
        try:
            final = runner.run()
            if final["state"] == "cancelled":
                raise gateway.Cancelled("cancelled")
            if final["state"] in ("failed", "limit", "timeout"):
                raise Conflict(final.get("text") or final["state"], retryable=False)
        except Conflict as error:
            if self.run and error.result.code not in {"erased", "unauthorized", "revoked"}:
                self._save(error.result)
                if error.result.code in {"mail_unauthorized", "unauthorized_watch", "not_found", "read_limit",
                                         "mail_changed", "grant_changed", "local_only", "scope_denied"}:
                    self.problem = None
                    return self._note({"state": "finished"}), None
            if error.result.code == "erased":
                raise gateway.Erased(self.run.message_id) from None
            if error.result.code == "context_limit":
                raise gateway.ContextLimit("decide", error.result.evidence) from None
            raise BadAnswer(error.result.code) from None
        return self._note(final), self.explanation
