"""One signed turn may contain several independently committed atomic batches.

The three existing ledger heads are the checkpoint. Only a live host that
observed the preceding commit can continue it. A new host reconciles instead.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..contracts import Result
from .catalog import Snapshot
from . import AUDIT_ASKED, AUDIT_CORRECT, AUDIT_REMEMBER, SERVER, consent, ledger


KINDS = AUDIT_CORRECT, AUDIT_ASKED, AUDIT_REMEMBER


@dataclass
class Chain:
    heads: tuple[int, ...] = ()
    count: int = 0
    destinations: set = field(default_factory=set)
    snapshot: Snapshot | None = None
    outcome: dict = field(default_factory=dict)

    def previous(self, conn, key):
        """Called under the ledger lock after authenticating the original message."""
        fixed = ledger.head(conn, AUDIT_CORRECT, key)
        if not fixed and not self.heads:
            return ()
        rows = [fixed, *(ledger.head(conn, k, key) for k in KINDS[1:])]
        if not self.heads and fixed:
            asked = rows[1]
            return Result("replayed", {**(fixed["payload"].get("outcome") or {}),
                                       "seen": asked["payload"].get("seen") if asked else None})
        if any(not r or r["device_id"] != SERVER for r in rows) or tuple(r["seq"] for r in rows) != self.heads:
            raise RuntimeError("batch checkpoint changed")
        return tuple(r["payload"] for r in rows)


def extend(prior, fixed, asked, kept):
    """Keep a cumulative head for recovery, deletion and old readers. Trace results stay per batch."""
    if not prior:
        return
    old, requested, saved = prior
    for current, earlier, keys in (
        (fixed, old, ("made", "found", "memory_ids", "reminder_ids")),
        (asked, requested, ("made",)),
        (kept, saved, ("made", "same")),
    ):
        for key in keys:
            current[key] = earlier[key] + current[key]
    fixed["observed"] = sorted(set(old["observed"]) | set(fixed["observed"]))
    before, after = old["outcome"], fixed["outcome"]
    combined = {**before, **after}
    for key in ("items", "effects", "lines"):
        if key in before or key in after:
            combined[key] = before.get(key, []) + after.get(key, [])
    combined["question"] = "\n".join(filter(None, (before.get("question"), after.get("question")))) or None
    fixed["outcome"] = combined
    asked["seen"] = consent.pack(consent.unpack(requested["seen"]) | consent.unpack(asked["seen"]))
