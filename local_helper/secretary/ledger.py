"""App 这层在总账里的记录（docs/秘书接口.md 第 7 节）：写进去、按编号读出来、拼成同步条目和接口里的对象（第 3.1 节）。

写一律走 ingest.append_batch（拿着 LEDGER_LOCK，seq 的顺序就是提交的顺序，按 seq 同步不会漏）。
同一个 ext_id 再写就是新版本；每一版的 t_event 取这次改动的时间。
读一律直接读总账（不等投影器）：同步、按编号找消息、提醒、某一轮的当前版本。
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timezone

from psycopg import Connection

from .. import ingest, sensitive
from ..blobstore import BlobStore
from ..ingest import ERASE
from ..projections import errand
from ..projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from . import (AUDIT_ASKED, AUDIT_CORRECT, CONSENT, CONVERSATION, CORRECTION, FACT, GATEWAY, HABIT, LEARN, MESSAGE, PROACTIVE, REMINDER, SERVER, SOURCE,
               TRUSTED_SQL, VOICE_MEMO)
from . import period, receipts, rules

SYNC_KINDS = (CONVERSATION, MESSAGE, PROACTIVE, REMINDER)
MEMORY_KINDS = (FACT, HABIT)        # 记住的事（memory.py）：只同步在对话里说过的（said_in 有值），App 在那一轮下面显示
# 更正记录（corrections.py）只同步在对话里改的（App 在那一轮下面显示“改了”）；问“以后都这样吗”（learn.py）、
# 发不发云端的授权（consent.py）都同步
ERASE_SOURCE = "local-helper"       # 删除记录（ledger.erase）的来源，和 erase.SOURCE 一样（这里不引 erase：它引着这个包）
SYNC_BYTES = 1 << 20          # 一页同步最多约 1 MiB
OFFLINE = 60_000              # 见 late


def now_ms() -> int:
    return int(time.time() * 1000)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def late(said_ms: int, got_ms: int) -> bool:
    """说完隔了 OFFLINE 以上才收到的话（手机断网时攒着的）：照说的那一刻算。差得不多的不算：几台设备的钟会差几秒。"""
    return got_ms - said_ms >= OFFLINE


# ───────────── 写 ─────────────

def record(kind: str, ext_id: str, payload: dict, t_ms: int, *, source: str = SOURCE) -> dict:
    tz = int(datetime.fromtimestamp(t_ms / 1000).astimezone().utcoffset().total_seconds() // 60)
    return {"source": source, "kind": kind, "ext_id": ext_id, "t_event_ms": t_ms, "t_captured_ms": now_ms(),
            "tz_offset_min": tz, "payload": payload}


def append(conn: Connection, blobs: BlobStore, device_id: str, recs: list[dict], max_bytes: int) -> list[int]:
    """一批写进总账（一个事务），返回每条的记录编号。"""
    raw = b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in recs)
    return ingest.append_batch(conn, blobs, device_id, ingest.sha256_hex(raw), raw, max_bytes, local=True)["seqs"]


# ───────────── 读 ─────────────

# place：它第一次写下的位置（同一个身份最小的 seq，彻底删了的版本也算），改写多少次都不变。App 按它排消息
_COLS = ("r.seq, r.source_id, r.kind, r.ext_id, r.t_event, r.t_captured, r.device_id, r.payload,"
         " (SELECT min(f.seq) FROM records f WHERE f.source_id = r.source_id AND f.kind = r.kind AND f.ext_id = r.ext_id) AS place")
_HEAD = " AND r.erased_by IS NULL ORDER BY r.t_captured DESC, r.seq DESC LIMIT 1"   # 彻底删掉的（erase.py）当没有


def head(conn: Connection, kind: str, ext_id: str) -> dict | None:
    """App 记录的当前版本（只认入口和 App 写的）。"""
    return conn.execute(f"SELECT {_COLS} FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.ext_id = %s"
                        f" AND {TRUSTED_SQL}" + _HEAD, (SOURCE, kind, ext_id)).fetchone()


def versions(conn: Connection, kind: str, ext_id: str) -> list[dict]:
    """App 记录的各个版本，先写的在前（只认入口和 App 写的，彻底删了的不算）。"""
    return conn.execute(f"SELECT {_COLS} FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.ext_id = %s"
                        f" AND r.erased_by IS NULL AND {TRUSTED_SQL} ORDER BY r.seq", (SOURCE, kind, ext_id)).fetchall()


def turn_head(conn: Connection, conversation: str, turn: int) -> dict | None:
    """这一轮在总账里的当前版本（只认秘书网关写的）。还没写（查资料、换代号时）是 None。"""
    return conn.execute(f"SELECT {_COLS} FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.ext_id = %s"
                        " AND r.device_id = %s" + _HEAD,
                        (GW_SOURCE, TURN, f"{conversation}/{turn}", GATEWAY)).fetchone()


def answered(conn: Connection, conversation: str, turn: int) -> dict:
    """答完的这一轮的当前版本；它这时已经彻底删了：抛 gateway.Erased。"""
    from ..gateway import Erased        # 网关也用这个包
    if (r := turn_head(conn, conversation, turn)) is None:
        raise Erased(f"{conversation}/{turn}")
    return r


def question(conn: Connection, conversation: str, turn: int) -> dict | None:
    """这一轮你发的那条消息。"""
    return conn.execute(f"SELECT {_COLS} FROM records r WHERE r.source_id = %s AND r.kind = %s"
                        " AND r.payload->>'conversation_id' = %s AND (r.payload->>'turn')::int = %s"
                        f" AND {TRUSTED_SQL}" + _HEAD, (SOURCE, MESSAGE, conversation, turn)).fetchone()


def by_seq(conn: Connection, seq: int) -> dict:
    """编号是 seq 的那一版。彻底删掉了的也给：erased_by 有值，payload 是空的。"""
    return conn.execute(f"SELECT {_COLS}, r.erased_by FROM records r WHERE r.seq = %s", (seq,)).fetchone()


def max_seq(conn: Connection) -> int:
    return conn.execute("SELECT coalesce(max(seq), 0) AS m FROM records").fetchone()["m"]


# ───────────── 对象（第 3.1 节）─────────────

def conversation_obj(r: dict) -> dict:
    return {"id": r["ext_id"], "title": r["payload"]["title"], "created_ms": ms(r["t_event"])}


def message_obj(r: dict) -> dict:
    """chat.message（你发的）或 chat.proactive（秘书主动发的）。"""
    p = r["payload"]
    if r["kind"] == MESSAGE:
        return {"id": r["ext_id"], "conversation_id": p["conversation_id"], "seq": r["seq"], "place": r["place"], "role": "user",
                "proactive": False, "text": p["text"], "created_ms": ms(r["t_event"]), "device_id": r["device_id"],
                "turn": p["turn"], "reason": None, "reminder_id": None}
    return {"id": r["ext_id"], "conversation_id": p["conversation_id"], "seq": r["seq"], "place": r["place"], "role": "assistant",
            "proactive": True, "text": p["text"], "created_ms": p.get("created_ms") or ms(r["t_event"]), "device_id": None,
            "turn": None, "reason": p.get("reason"), "reminder_id": p.get("reminder_id"), "memo": memo_obj(p),
            "learn_id": p.get("learn_id"), "fixed_ms": p.get("fixed_ms"),      # 改过的（outages.py）带着头一次说的时刻
            "quiet": p.get("quiet", False)}


def memo_obj(p: dict) -> dict | None:
    """从口述备忘筛出来的（memos.py）：哪条备忘、开始录的时刻、在录音里第几秒说的（“记下了什么”那条消息没有 at_s）。"""
    m = p.get("memo")
    return m and {"ext_id": m["ext_id"], "t_ms": m["t_ms"], "at_s": m.get("at_s")}


def answer_obj(r: dict) -> dict:
    """一轮答完（gateway.turn 的 done 版）时的回答消息，编号 <对话>/<轮次>。"""
    p = r["payload"]
    return {"id": r["ext_id"], "conversation_id": p["conversation"], "seq": r["seq"], "place": r["place"], "role": "assistant",
            "proactive": False, "text": p["answer"], "created_ms": ms(r["t_captured"]), "device_id": None,
            "turn": p["turn"], "reason": None, "reminder_id": None}


def cloud_called(p: dict) -> bool:
    """记录里还没有这个字段（网关改版之前写的）：按有没有外发全文来定，即有没有走到 sent。"""
    return p["cloud_called"] if "cloud_called" in p else "outgoing" in p


def turn_obj(r: dict, question_message_id: str) -> dict:
    """gateway.turn 的一版 → 轮次摘要。answered_by：cloud / local（只在本机答的，model 是本地模型；以前的记录没有，是 null）。"""
    p = r["payload"]
    ended = p["status"] in ("done", "failed")
    return {"conversation_id": p["conversation"], "turn": p["turn"], "question_message_id": question_message_id,
            "answer_message_id": r["ext_id"] if p["status"] == "done" else None, "status": p["status"],
            "error": p.get("error"), "error_code": p.get("error_code"), "cloud_called": cloud_called(p),
            "started_ms": ms(r["t_event"]), "ended_ms": ms(r["t_captured"]) if ended else None,
            "model": (p.get("models") or {}).get("local" if p.get("answered_by") == "local" else "cloud"),
            "answered_by": p.get("answered_by")}


def reminder_obj(r: dict) -> dict:
    p = r["payload"]
    return {"id": r["ext_id"], "conversation_id": p["conversation_id"], "text": p["text"], "due_ms": p["due_ms"],
            "tz": p["tz"], "status": p["status"], "created_ms": p["created_ms"], "fired_ms": p["fired_ms"],
            "origin": p["origin"], "turn": p["turn"],
            "repeat": p.get("repeat"), "done_ms": p.get("done_ms"), "skipped_ms": p.get("skipped_ms"),    # 重复的提醒才有
            "memo": memo_obj(p),                                       # 从口述备忘筛出来的；别的是 null
            "when": p.get("when"), "how": p.get("how")}                # 说时间的原话、怎么换算的；命令行建的没有


def memory_entry(r: dict) -> dict:
    """记住的事的一版（总账的一行）→ 一条：payload 加上 id、kind、seq、这一版的时间（memory.py）；rule 只留现在认得的（rules.known）。写着从哪天起不是了的（period.py），到了那天
    就算被换掉了。"""
    p, over = r["payload"], period.spans(r["payload"]["line"])[1]
    ended = {"status": "replaced", "ended": over.isoformat()} if over and p["status"] == "active" and over <= period.today() else {}
    return {**p, **ended, "rule": rules.known(p.get("rule")), "id": r["ext_id"], "kind": r["kind"], "seq": r["seq"], "changed_ms": ms(r["t_event"])}


def came_from(conn: Connection, e: dict) -> list[str]:
    """记住的这一条，和它一路挪来以前的那几条（moved_from）的编号，它自己在最前。"""
    ids, todo = [e["id"]], e.get("moved_from", [])
    while todo:
        ids += [x["id"] for x in todo if x["id"] not in ids]
        rows = conn.execute("SELECT payload->'moved_from' AS old FROM records WHERE seq = ANY(%s)", ([x["seq"] for x in todo],)).fetchall()
        todo = [x for r in rows for x in r["old"] or [] if x["id"] not in ids]
    return ids


def memory_obj(e: dict, states=None) -> dict:
    """App 看到的一条记住的事（同步、GET / POST / PATCH /v1/memory 的回答，第 3.10 节）。values_filled：这一句里要换代号的
    名字填好了没有（没填好不发云端；习惯管着程序哪一样也是那时认的）。rule：这一句管到了程序的哪一样；说到“发不发出去”的，
    写清楚那只认他点的。was：以前是这样、后来变了的，从什么时候到什么时候（period.was）；别的是 null。"""
    from .memory import ban_info

    said, ban = e["said_in"] or {}, ban_info(e)
    state = states(e, ban) if ban and states else None
    return {"id": e["id"], "kind": "fact" if e["kind"] == FACT else "habit", "line": e["line"], "section": e["section"],
            "status": e["status"], "replaced_by": e["replaced_by"], "removed_by": e["removed_by"], "origin": e["origin"]["by"],
            "conversation_id": said.get("conversation_id"), "turn": said.get("turn"), "created_ms": e["created_ms"],
            "changed_ms": e["changed_ms"], "rule": rules.managed(e["line"], e.get("rule"), e.get("hush")), "values_filled": e["values"] is not None,
            "was": was(e), **({"ban": ban} if ban else {}), **({"ban_state": state} if state else {})}


def was(e: dict) -> str | None:
    """记住的一条以前是这样、后来变了的（换掉了、记着哪天变的；后来从以前的里去掉了的也是）：从什么时候到什么时候。他说记错了的、撤销了的不算：那不是以前的样子。"""
    if e["status"] == "active" or not e.get("ended"):
        return None
    return period.was(e["line"], datetime.fromtimestamp(e["created_ms"] / 1000).astimezone().date(), date.fromisoformat(e["ended"]))


def correction_obj(r: dict) -> dict:
    """App 看到的一处在对话里的改动（同步里的 correction 条目、PATCH /v1/corrections/{id} 的回答，接口 3.11）。"""
    from .corrections import obj
    return obj(r)


def learn_obj(r: dict) -> dict:
    """App 看到的一次“以后都这样吗”（同步里的 learn 条目、PATCH /v1/learn/{id} 的回答，接口 3.12）。about：habit（以后都这样吗）、
    name（一个名字是不是隐私）、cloud（发不发云端，status 是 asked、once、always、never）。effect：答完以后有什么不一样，一句（只有 habit 的有）。"""
    p = r["payload"]
    return {"id": r["ext_id"], "about": {"name": "name", "cloud": "cloud"}.get(p.get("point"), "habit"), "line": p["line"],
            "status": p["status"], "habit_id": p["habit_id"], "effect": p.get("effect"),
            "message_id": p["message_id"], "created_ms": p["created_ms"], "changed_ms": ms(r["t_event"])}


def consent_obj(r: dict) -> dict:
    """App 看到的一类授权变了（同步里的 consent 条目，接口 3.13）。为什么（why）不在这里：要给人看就取 GET /v1/consent。"""
    p = r["payload"]
    return {"topic": p["topic"], "name": sensitive.TOPICS[p["topic"]], "send": p["send"], "changed_ms": ms(r["t_event"])}


# ───────────── 同步（第 3.2 节）─────────────

# 彻底删掉的（erase.py）不给：内容已经清空。删除记录（ledger.erase）在它自己的位置上给一条 erased（第 3.2 节），
# App 照着把本机那一份删掉
_SYNC = (f"SELECT {_COLS} FROM records r WHERE r.seq > %s AND r.source_id IN (%s, %s, %s) AND r.erased_by IS NULL AND ("
         f" (r.source_id = %s AND r.kind = ANY(%s) AND {TRUSTED_SQL})"
         " OR (r.source_id = %s AND r.kind = ANY(%s) AND r.device_id = %s AND r.payload->>'said_in' IS NOT NULL)"
         " OR (r.source_id = %s AND r.kind = %s AND r.device_id = %s AND r.payload->'where'->>'by' = 'chat')"
         " OR (r.source_id = %s AND r.kind = %s AND r.device_id = %s AND r.payload->>'status' NOT IN ('pending', 'dropped'))"
         " OR (r.source_id = %s AND r.kind = %s AND r.device_id = %s)"
         " OR (r.source_id = %s AND r.kind = %s AND r.device_id = %s AND r.payload->>'conversation' IN"
         "     (SELECT c.ext_id FROM records c WHERE c.source_id = %s AND c.kind = %s AND c.erased_by IS NULL))"
         " OR (r.source_id = %s AND r.kind = %s))"
         " ORDER BY r.seq LIMIT %s")


def erased_items(conn: Connection, r: dict, states=None) -> list[dict]:
    """一条删除记录 → 一条 erased 同步条目（seq 是删除记录的）：它清空的 App 这层的东西，App 删掉本机那一份。
    秘书的记录按身份删（整个对话，或 --turns 从某一轮起，erase.py）：所有版本一起删、以后再送来也拒收，列出来的就是没了。
    只擦掉几个字的那几轮（erase._scrub）旧版本清空了、新版本还在：不列，新版本在它自己的位置上照常给。
    “秘书”对话只清空，它自己那条不删：conversations 里没有它。
    口述备忘（voice.memo）一个版本都不剩的列进 memos（手机删掉缓存的文字和那一行）。
    记住的事按版本删（删对话时只删从那里来的版本，你亲手改的留着）：一版不剩的列进 memory；还剩的、说它的那一轮也还在的
    另给一条 memory 条目（现在的样子，可能回到了以前的版本；那一轮删了的 App 跟着对话、轮次一起删掉）。
    办的事总是整件删（erase._errand_all）：删到了哪件的记录，列出哪件的编号（errands），App 重新取“它替你定的”。
    一条都不涉及 App 的删除：没有条目。"""
    gone: dict[str, list] = {"conversations": [], "messages": [], "reminders": [], "turns": [], "memos": [], "memory": [],
                             "corrections": [], "learns": [], "errands": []}
    gone["errands"] = [x["id"] for x in conn.execute(
        "SELECT DISTINCT split_part(ext_id, '/', 1) AS id FROM records WHERE erased_by = %s AND source_id = %s ORDER BY 1",
        (r["seq"], errand.SOURCE))]
    for key, kind in (("corrections", CORRECTION), ("learns", LEARN)):       # 更正、问“以后都这样吗”：只按身份删
        gone[key] = [x["ext_id"] for x in conn.execute(
            "SELECT DISTINCT ext_id FROM records WHERE erased_by = %s AND source_id = %s AND kind = %s ORDER BY 1",
            (r["seq"], SOURCE, kind))]
    gone["memos"] = [x["ext_id"] for x in conn.execute(
        "SELECT DISTINCT r.ext_id FROM records r WHERE r.erased_by = %s AND r.kind = %s AND NOT EXISTS (SELECT 1 FROM records n"
        " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL) ORDER BY 1",
        (r["seq"], VOICE_MEMO))]
    for x in conn.execute("SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r WHERE r.erased_by = %s AND"
                          " ((source_id = %s AND kind = ANY(%s)) OR (source_id = %s AND kind = %s)) AND NOT EXISTS (SELECT 1 FROM"
                          " records n WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id"
                          " AND n.erased_by IS NULL) ORDER BY 1, 2, 3",
                          (r["seq"], SOURCE, list(SYNC_KINDS), GW_SOURCE, TURN)):
        kind, ext_id = x["kind"], x["ext_id"]
        if kind == CONVERSATION:
            gone["conversations"].append(ext_id)
        elif kind == REMINDER:
            gone["reminders"].append(ext_id)
        elif kind == TURN:
            conv, turn = ext_id.rsplit("/", 1)
            gone["turns"].append({"conversation_id": conv, "turn": int(turn)})
            gone["messages"].append(ext_id)                  # 这一轮的回答（编号是「对话/轮次」）
        else:
            gone["messages"].append(ext_id)
    kept, dropped = [], set(gone["conversations"]) | {(t["conversation_id"], t["turn"]) for t in gone["turns"]}
    for x in conn.execute("SELECT DISTINCT kind, ext_id FROM records WHERE erased_by = %s AND source_id = %s AND kind = ANY(%s)"
                          " ORDER BY 1, 2", (r["seq"], SOURCE, list(MEMORY_KINDS))):
        h = conn.execute(f"SELECT {_COLS} FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.ext_id = %s"
                         " AND r.device_id = %s" + _HEAD, (SOURCE, x["kind"], x["ext_id"], SERVER)).fetchone()
        said = h and h["payload"]["said_in"]
        if h is None:
            gone["memory"].append(x["ext_id"])
        elif said and not dropped & {said["conversation_id"], (said["conversation_id"], said["turn"])}:
            kept.append({"seq": r["seq"], "type": "memory", "memory": memory_obj(memory_entry(h), states)})   # 那一轮还在：显示新样子
    return ([{"seq": r["seq"], "type": "erased", "erased": gone}] if any(gone.values()) else []) + kept


def _items(conn: Connection, r: dict, questions: dict, states=None) -> list[dict]:
    seq, kind = r["seq"], r["kind"]
    if kind == ERASE:
        return erased_items(conn, r, states)
    if kind == CONVERSATION:
        return [{"seq": seq, "type": "conversation", "conversation": conversation_obj(r)}]
    if kind in (MESSAGE, PROACTIVE):
        return [{"seq": seq, "type": "message", "message": message_obj(r)}]
    if kind == REMINDER:
        return [{"seq": seq, "type": "reminder", "reminder": reminder_obj(r)}]
    if kind in MEMORY_KINDS:
        return [{"seq": seq, "type": "memory", "memory": memory_obj(memory_entry(r), states)}]
    if kind == CORRECTION:
        return [{"seq": seq, "type": "correction", "correction": correction_obj(r)}]
    if kind == LEARN:
        return [{"seq": seq, "type": "learn", "learn": learn_obj(r)}]
    if kind == CONSENT:
        return [{"seq": seq, "type": "consent", "consent": consent_obj(r)}]
    p = r["payload"]
    if (p["conversation"], p["turn"]) not in questions:     # 不是 App 发的这一轮（比如对着 App 的对话跑了 local-helper ask）
        return []
    out = [{"seq": seq, "type": "turn", "turn": turn_obj(r, questions[(p["conversation"], p["turn"])])}]
    if p["status"] == "done":
        out.append({"seq": seq, "type": "message", "message": answer_obj(r)})
    return out


def questions_for(conn: Connection, conversations: set[str]) -> dict[tuple[str, int], str]:
    """（对话，轮次）→ 你发的那条消息的编号。"""
    rows = conn.execute(f"SELECT r.ext_id, r.payload FROM records r WHERE r.source_id = %s AND r.kind = %s"
                        f" AND r.erased_by IS NULL AND r.payload->>'conversation_id' = ANY(%s) AND {TRUSTED_SQL}",
                        (SOURCE, MESSAGE, list(conversations))).fetchall()
    return {(x["payload"]["conversation_id"], x["payload"]["turn"]): x["ext_id"] for x in rows}


def receipt_items(outcome: dict):
    """A claimed success must match the corresponding committed effect, including its ID."""
    effects = outcome.get("effects") or []
    items = outcome.get("items") or []  # Earlier atomic receipts contained effects only.
    for i in range(max(len(items), len(effects))):
        effect = effects[i] if i < len(effects) else {}
        unchanged = effect.get("unchanged") or (
            not items and effect.get("created") is False and not effect.get("watch"))
        actual = "unchanged" if unchanged else "executed"
        item = items[i] if i < len(items) else {**effect, "status": actual}
        if item["status"] in ("executed", "unchanged") and (
                not effect.get("id") or item["status"] != actual or item.get("tool") != effect["tool"]
                or item.get("id", effect["id"]) != effect["id"]):
            yield {"tool": item.get("tool"), "status": "unknown"}, {}
        else:
            yield item, effect


def safe_failures(conn: Connection, rows: list[dict]) -> list[dict]:
    """One lookup per page with failures. Never expose exception text as an action receipt."""
    keys = [r["ext_id"] for r in rows if r["kind"] == TURN and r["payload"]["status"] == "failed"
            and r["payload"].get("error_code") not in ("cancelled", "material_erased")]
    if not keys:
        return rows
    errors = {}
    for row in conn.execute(
        "SELECT a.ext_id, a.payload->'outcome'->'items' AS items, a.payload->'outcome'->'effects' AS effects,"
        " a.payload->'outcome'->>'error' AS error, a.payload->'outcome'->>'question' IS NOT NULL AS pending,"
        " a.payload->'outcome' IS NULL OR s.seq IS NULL AS lost"
        " FROM records a LEFT JOIN records s ON s.source_id=a.source_id AND s.device_id=a.device_id AND s.kind=%s"
        " AND s.ext_id=a.ext_id AND s.erased_by IS NULL WHERE a.source_id=%s AND a.kind=%s AND a.device_id=%s"
        " AND a.erased_by IS NULL AND a.ext_id=ANY(%s) AND a.payload->>'because'='agent'",
        (AUDIT_ASKED, SOURCE, AUDIT_CORRECT, SERVER, keys)):
        states = [item["status"] for item, _ in receipt_items(row)]
        if row["lost"]:
            states = ["unknown"]
        elif row["pending"]:
            states.append("needs_input")
        elif row["error"] and not states:
            states.append("not_executed")
        if states:
            labels = dict.fromkeys(receipts.STATUS.get(s, "结果未知") for s in states)
            errors[row["ext_id"]] = "回答中断。操作结果为" + "、".join(labels) + "，请核对记录。"
    return [{**r, "payload": {**r["payload"], "error": errors[r["ext_id"]]}}
            if r["kind"] == TURN and r["payload"]["status"] == "failed" and r["ext_id"] in errors else r for r in rows]


def sync_page(conn: Connection, after: int, limit: int, states=None) -> dict:
    """after 之后的条目，最多 limit 条、约 1 MiB；同一个 seq 的条目一起给，不拆开。"""
    rows = conn.execute(_SYNC, (after, SOURCE, GW_SOURCE, ERASE_SOURCE, SOURCE, list(SYNC_KINDS), SOURCE,
                                list(MEMORY_KINDS), SERVER, SOURCE, CORRECTION, SERVER, SOURCE, LEARN, SERVER, SOURCE, CONSENT, SERVER,
                                GW_SOURCE, TURN, GATEWAY, SOURCE, CONVERSATION, ERASE_SOURCE, ERASE, limit + 1)).fetchall()
    questions = questions_for(conn, {r["payload"]["conversation"] for r in rows if r["kind"] == TURN})
    items: list[dict] = []
    size, cursor, used = 0, after, 0
    for r in safe_failures(conn, rows):
        its = _items(conn, r, questions, states)
        n = sum(len(json.dumps(i, ensure_ascii=False).encode()) for i in its)
        if items and (len(items) + len(its) > limit or size + n > SYNC_BYTES):
            break
        items += its
        size, cursor, used = size + n, r["seq"], used + 1
    # 跳过的记录（不是 App 发的那一轮）也推进游标；取满了 limit + 1 行就当还有
    return {"items": items, "cursor": str(cursor), "more": used < len(rows) or len(rows) > limit}


def iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat() if t else None
