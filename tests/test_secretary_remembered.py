"""Shared fixtures for signed turns. Only explicit decisions cross the model boundary."""
from test_secretary import REMEMBER
from test_secretary_memory import say
from local_helper.secretary import memory, ledger


def turn(lh, conv, n, text, *, heard=(), answer=None, remember=False):
    client = lh.client()
    say(lh, client, text, list(heard), conv=conv, answer=answer or "好的。")
    return noted(lh.env, conv)


def noted(env, conv: str) -> str:
    """这个对话最近一轮的本机备注，接着程序在回答末尾自己跟他说的几行。"""
    p = env.scalar("SELECT payload FROM records WHERE kind = 'gateway.turn' AND payload->>'conversation' = %s ORDER BY seq DESC LIMIT 1", conv)
    note, own = ([x for x in (y or "").split("\n") if x] for y in (p.get("local_note"), (p.get("ask") or {}).get("said")))
    return "\n".join([*note, *own])


def forget(lh) -> None:
    """清空，下一句从头来。"""
    with memory.locked(lh.env.pool) as conn, conn.transaction():
        t = ledger.now_ms()
        memory.append(lh.app.memory_files(), conn, [memory.version(e, {"status": "removed", "removed_by": "app"}, {"by": "app"}, t) for e in memory.active(conn)])


def active(h: dict) -> list[str]:
    return [x["line"] for x in h.values() if x["status"] == "active"]


def kept(env) -> dict:
    """最近一轮记他说的话的留底。"""
    return env.scalar("SELECT payload FROM records WHERE kind = 'audit.remember' ORDER BY seq DESC LIMIT 1")


def person(line: str, *names: str) -> dict:
    return {"kind": "chat.fact", "line": line, "values": [{"value": n, "type": "人物", "who": None} for n in names]}
