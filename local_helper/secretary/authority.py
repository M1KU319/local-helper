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


def scope(entry: dict) -> set[str]:
    # Preserve existing explicit scopes even on older entries without an enforcement label.
    if entry["kind"] != HABIT:
        return set()
    deny = (entry.get("terms") or {}).get("deny")
    return {x for x in deny if isinstance(x, str) and x in TOOLS} if isinstance(deny, list) else set()


def blocked(entries) -> dict[str, str]:
    return {tool: e["id"] for e in entries if e.get("status", "active") == "active"
            and not period.coming(e["line"]) and not period.past(e["line"]) for tool in scope(e)}


def require(conn, *tools: DeniedTool) -> None:
    from . import memory
    if tools:
        policies = blocked(memory.active(conn, (HABIT,)))
        for tool in tools:
            if tool in policies:
                raise Conflict("forbidden", tool=tool, policy=policies[tool], retryable=False)
