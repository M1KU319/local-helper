"""Authorization checks run inside the caller's ledger transaction."""
from __future__ import annotations

from typing import get_args

from ..contracts import Conflict, DeniedTool
from . import HABIT, period

TOOLS = frozenset(get_args(DeniedTool))


def device(conn, device_id: str) -> None:
    """Bind a signed App request to a still-active pairing through commit."""
    row = conn.execute("SELECT 1 FROM devices WHERE device_id=%s AND sign_pub IS NOT NULL"
                       " AND revoked_at IS NULL FOR SHARE", (device_id,)).fetchone()
    if not row:
        raise Conflict("revoked", retryable=False)


def collector(conn, device_id: str) -> None:
    """A ledger source may be a paired App or a token-authenticated collector."""
    row = conn.execute("SELECT sign_pub IS NOT NULL AS signed FROM devices"
                       " WHERE device_id=%s AND revoked_at IS NULL FOR SHARE", (device_id,)).fetchone()
    if not row or (not row["signed"] and not conn.execute(
            "SELECT 1 FROM tokens WHERE device_id=%s AND revoked_at IS NULL AND scopes && ARRAY['write','admin']"
            " LIMIT 1 FOR SHARE", (device_id,)).fetchone()):
        raise Conflict("revoked", retryable=False)


def scope(entry: dict) -> set[str]:
    # Preserve existing explicit scopes even on older entries without an enforcement label.
    if entry["kind"] != HABIT:
        return set()
    deny = (entry.get("terms") or {}).get("deny")
    return {x for x in deny if isinstance(x, str) and x in TOOLS} if isinstance(deny, list) else set()


def applicability(entry: dict) -> str:
    """Calendar lifecycle, independent of whether an enforceable scope exists."""
    status = entry.get("status", "active")
    if status == "removed":
        return "revoked"
    if period.past(entry["line"]):
        return "expired"
    if status != "active":
        return "revoked"
    return "pending" if period.coming(entry["line"]) else "active"


def blocked(entries) -> dict[str, str]:
    return {tool: e["id"] for e in entries if applicability(e) == "active" for tool in scope(e)}


def require(conn, *tools: DeniedTool) -> None:
    from . import memory
    if tools:
        policies = blocked(memory.active(conn, (HABIT,)))
        for tool in tools:
            if tool in policies:
                raise Conflict("forbidden", tool=tool, policy=policies[tool], retryable=False)
