"""Local retrieval over caller-authorized dictionary rows and typed person links."""

from __future__ import annotations

from ..pseudonym import normalize

PERSON = "人物"


def term(value: str) -> str:
    return normalize(value).casefold()


def said(e: dict) -> list[tuple[str, str]]:
    """Only relations recorded by memory.check_values. The source line is not a query."""
    return [(v["who"], v["value"]) for v in e["values"] or () if v["type"] == PERSON and v.get("who")]


def aliases(words: list[str], facts: list[dict], rows: list[list[str]]) -> list[str]:
    """Return additional search terms. Never infer identity or choose between matches."""
    requested = {term(w) for w in words}
    found: dict[str, str] = {}

    def expand(keys: set[str]) -> None:
        # A spelling shared by two rows does not join their owners.
        if not keys:
            return
        for row in rows:
            if any(term(v) in keys for v in row):
                for v in row:
                    found.setdefault(term(v), v)

    expand(requested)
    direct = requested | found.keys()
    for e in facts:
        for who, name in said(e):
            if term(who) in direct:
                found.setdefault(term(name), name)
            if term(name) in direct:
                found.setdefault(term(who), who)
    expand(found.keys() - direct)
    return [v for k, v in found.items() if k and k not in requested]
