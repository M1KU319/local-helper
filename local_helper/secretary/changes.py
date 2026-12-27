"""Prepare a local batch against one committed base. No inference, network or conversation required."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from ..contracts import Conflict, Remember
from . import (CONVERSATION, HABIT, INBOX, INBOX_TITLE, REMINDER, consent, inputs, ledger, memory,
               memory_actions, reminders, watches)


def current(row: dict | None, key: str, version: int, versions: dict):
    if row is None or key not in versions:
        raise Conflict("not_found", target=key)
    if row["seq"] != versions[key]:
        raise Conflict("stale", target=key, submitted=version, observed=versions[key], current=row["seq"])
    if versions[key] != version:
        raise Conflict("invalid_version", target=key, submitted=version, observed=versions[key])
    if row.get("payload", row)["status"] != "active":
        raise Conflict("inactive", target=key)


def verify(conn, records, seqs):
    if len(seqs) < len(records):
        raise Conflict("write_rejected", retryable=False)
    for r in records:
        head = ledger.head(conn, r["kind"], r["ext_id"])
        if not head or any(head["payload"].get(k) != v for k, v in r["payload"].items() if k != "seen"):
            raise Conflict("verification_failed", retryable=False)
        if "seen" in r["payload"] and not consent.unpack(r["payload"]["seen"]) <= consent.unpack(head["payload"]["seen"]):
            raise Conflict("verification_failed", retryable=False)


# Only this domain supports atomic mixed edits. Other tools never need membership here.
HANDLERS = {
    "remember": memory_actions.save, "forget": memory_actions.forget,
    "remind": reminders.add, "cancel": reminders.edit, "skip": reminders.edit,
    "move": reminders.edit, "rename": reminders.edit,
}


@dataclass
class Batch:
    conn: object
    device_id: str
    settings: object
    now: datetime
    t: int
    where: dict
    origin: dict
    seen: set
    versions: dict
    require: Callable
    stamp: dict
    private: dict
    message: inputs.Message | None = None
    destinations: set = field(default_factory=set)
    records: list = field(default_factory=list, init=False)
    effects: list = field(default_factory=list, init=False)
    corrections: list = field(default_factory=list, init=False)
    added: list = field(default_factory=list, init=False)
    saved: list = field(default_factory=list, init=False)
    repeated: list = field(default_factory=list, init=False)
    edits: dict = field(default_factory=dict, init=False)
    conditions: dict = field(default_factory=dict, init=False)
    touched: set = field(default_factory=set, init=False)

    @property
    def message_id(self):
        return self.origin["message_id"]  # Only signed requests can register a watch.

    @property
    def memories(self):
        return [x["id"] for x in self.effects if x["tool"] in ("remember", "forget")]

    def observed(self, row, target, version):
        current(row, target, version, self.versions)

    def unique(self, destination, **evidence):
        if destination in self.destinations:
            raise Conflict("duplicate_action", **evidence)
        self.destinations.add(destination)

    def apply(self, actions, files):
        memory_actions.check_bans(self.conn, actions)
        if any(isinstance(a, Remember) or a.tool == "forget" for a in actions):
            self.entries = memory.as_now(self.conn)
            self.ids = memory.Ids(self.conn)
            self.before = memory.Before(self.conn)
        if self.message is None and any(a.tool == "remind" for a in actions):
            if not ledger.head(self.conn, CONVERSATION, INBOX):
                self.records.append(ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": INBOX_TITLE}, self.t))
        for action in actions:
            HANDLERS[action.tool](self, action)
        ids = self.memories
        if len(set(ids)) != len(ids):
            raise Conflict("duplicate_action")
        for target, (row, patch, _) in self.edits.items():
            p = row["payload"]
            if any(p.get(k) != v for k, v in patch.items()):
                changed = {**p, **patch, "seen": consent.pack(consent.unpack(p.get("seen")) | self.seen)}
                self.records.append(ledger.record(REMINDER, target, changed, self.t))
        if self.conditions:
            from .dependencies import validate_graph

            for mid, spec in self.conditions.items():
                if spec and not (spec["paused"] and mid in self.entries):
                    for target in spec.get("task_ids", ()):
                        self.require("remember", target, kind="habit")
            cancelled = {key for key, (_, patch, _) in self.edits.items() if patch.get("status") == "cancelled"}
            validate_graph(self.conn, self.entries, self.conditions, self.versions, cancelled)
        if self.records:
            verify(self.conn, self.records, memory.append(files, self.conn, self.records))
        for effect in self.effects:
            if effect.get("watch"):
                entry = memory.head(self.conn, HABIT, effect["id"])
                state = watches.state(self.conn, entry, self.now, self.settings)
                if not state:
                    raise Conflict("verification_failed", retryable=False)
                effect["condition"] = state
