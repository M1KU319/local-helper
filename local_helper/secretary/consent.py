"""发不发云端，问他（docs/秘书后台.md「他本人的私事」）。网关认出一轮的问题和资料里有他本人、家里人的私事（../sensitive.py），
照“我的习惯”里的规矩办（rules.cloud_rules）；有没定规矩的类，这一轮先只在本机答。答完（入口 work 的收尾）：

  after()   认出了私事：写一条决定记录（point cloud：认出了哪几类、照哪条规矩办的，带依据）；有要问的类，在这个对话里发一张
            卡片（chat.proactive，reason cloud，带 learn_id）和要他答的那一问（chat.learn，point cloud，topics：问的几类）
  answer()  他点了卡片上的一样（PATCH /v1/learn/{id}）：
              once    这次发：只这一轮发云端重答，不记规矩
              always  这类以后都发：每一类记一条习惯（「健康的事可以发给云端（换代号）」），再发这一轮
              never   这类不发：每一类记一条习惯（「健康的事不发给云端，只在本机答」），这一轮的本机回答照旧
            每一样都写决定记录（依据：你说的）。重发在后台线程里（gateway.resend）：答完的那一版同步到 App，换掉本机的回答。
"""

from __future__ import annotations

import uuid

from psycopg import Connection

from .. import erase, sensitive
from . import HABIT, LEARN, SERVER, SOURCE, decisions, ledger, memory, rules
from .learn import Answered

ONCE, ALWAYS, NEVER = "once", "always", "never"
ANSWERS = tuple(decisions.CLOUD_ANSWERS)
QUESTION = "这个问题要把你的{topics}信息发给云端的大模型（名字换成代号），它答得更好。发吗？"


def questions(conn: Connection, lid: str | None = None) -> list[dict]:
    """问过的发不发云端（chat.learn 的当前版本），先问的在前。lid：只要这一次。"""
    rows = conn.execute(
        "SELECT DISTINCT ON (ext_id) seq, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s"
        " AND device_id = %s AND erased_by IS NULL AND payload->>'point' = %s AND (%s::text IS NULL OR ext_id = %s)"
        " ORDER BY ext_id, t_captured DESC, seq DESC", (SOURCE, LEARN, SERVER, decisions.CLOUD, lid, lid)).fetchall()
    return sorted(rows, key=lambda r: r["payload"]["created_ms"])


def _decision(p: dict, sens: dict, *, message_id: str | None, t: int) -> dict:
    """这一轮认出了哪几类、照哪条规矩办的。依据取最弱的一环：有要问的（没定规矩）是我自己定的，都照规矩办的是你的习惯。"""
    turn_ref = {"kind": "gateway.turn", "id": f"{p['conversation']}/{p['turn']}"}
    habits = [{"kind": HABIT, "id": r["habit_id"]} for r in sens["rules"].values()]
    ruled = "；".join(f"按你的习惯「{r['line']}」" for r in sens["rules"].values())
    seen = f"认出这一轮要发的有你的{sensitive.seen(sens, p['codes'])}"
    if sens["action"] == "cloud":
        chose, basis = "发给云端（名字换成代号）", decisions.HABIT
    elif not sens["ask"]:
        chose, basis = "只在本机答，没发给云端", decisions.HABIT
    else:
        chose, basis = f"这一轮只在本机答，先问你{sensitive.names(sens['ask'])}发不发", decisions.SELF
        ruled = "；".join(x for x in (ruled, f"你还没定{sensitive.names(sens['ask'])}发不发给云端：拿不准的先不发") if x)
    return decisions.record(decisions.CLOUD, chose, basis, f"{seen}；{ruled}", by=decisions.MODEL, conversation_id=p["conversation"],
                            turn=p["turn"], message_id=message_id, refs=[turn_ref, *habits],
                            detail={"found": sens["found"], "ask": sens["ask"], "action": sens["action"]},
                            model=(p.get("models") or {}).get("local"), prompt=sens["prompt"], t_ms=t)


def after(app, conversation: str, turn: int) -> str | None:
    """一轮答完：认出了私事就写决定记录；有要问的类，发卡片。返回问的编号（没问是 None）。
    读那一轮到写之间有记录被彻底删了：抛 gateway.Stale，调用方重来。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        p = ledger.turn_head(conn, conversation, turn)["payload"]
    sens = p.get("sensitive")
    if not sens or not sens["found"]:
        return None
    t = ledger.now_ms()
    if not sens["ask"]:
        app.write([_decision(p, sens, message_id=None, t=t)], since=since, conv=conversation)
        return None
    lid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    d = _decision(p, sens, message_id=mid, t=t)
    text = QUESTION.format(topics=sensitive.names(sens["ask"]))
    app.say(conversation, "cloud", text, text[:60], since=since, message_id=mid, push=False,
            extra={"learn_id": lid, "decision_id": d["payload"]["decision_id"]}, also=[d, ledger.record(LEARN, lid, {
                "learn_id": lid, "conversation_id": conversation, "turn": turn, "topics": sens["ask"],
                "line": "、".join(sensitive.TOPICS[k] for k in sens["ask"]), "correction_id": None,
                "decision_id": d["payload"]["decision_id"], "point": decisions.CLOUD, "action": None, "status": "asked",
                "message_id": mid, "habit_id": None, "habit_ids": [], "answered": None, "created_ms": t}, t)])
    return lid


def answer(app, lid: str, how: str, device_id: str) -> dict:
    """他点了卡片上的一样（how：once、always、never）。答过一样的原样返回；答法不一样：Answered；彻底删了：memory.Gone。"""
    files, t = app.memory_files(), ledger.now_ms()
    with memory.locked(files.pool) as conn:
        memory.pull(files, conn)
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (memory.LEDGER_LOCK,))
            rows = questions(conn, lid)
            if not rows:
                raise memory.Gone(lid)
            q = rows[0]["payload"]
            if q["status"] != "asked":
                if q["status"] != how:
                    raise Answered(lid)
                return ledger.learn_obj(rows[0])
            said = f"我问你发不发，你点了“{decisions.CLOUD_ANSWERS[how]}”"
            where = {"conversation_id": q["conversation_id"], "turn": q["turn"], "message_id": q["message_id"]}
            done, recs, lines = {**q, "status": how, "answered": {"device_id": device_id, "t_ms": t}}, [], []
            if how != ONCE:              # 每一类一条习惯（values 是 []：没有要换代号的值，不用模型填）；管着同一类的旧习惯被它换掉
                ids, now, cause = memory.Ids(conn), memory.active(conn, (HABIT,)), {"by": "consent", "learn_id": lid, "device_id": device_id}
                for k in q["topics"]:
                    hid, line = ids(HABIT), rules.cloud_line(k, how == ALWAYS)
                    rule = rules.parse_cloud(line)
                    recs += [memory.new(HABIT, hid, line, None, [], {"by": "learned", "learn_id": lid}, None, cause, t, rule=rule),
                             *memory.replacing(now, hid, rule, cause, t),
                             decisions.record(decisions.REMEMBER, f"记下了（你的习惯）：{line}", decisions.SAID, said,
                                              by=decisions.CODE, memory_id=hid, refs=[{"kind": LEARN, "id": lid}, {"kind": HABIT, "id": hid}],
                                              t_ms=t, **where)]
                    done["habit_ids"] = [*done["habit_ids"], hid]
                    lines.append(line)
                done.update(habit_id=done["habit_ids"][0], line="；".join(lines))
            if how != NEVER:
                recs.append(decisions.record(decisions.CLOUD, "这一轮发给云端重答（名字换成代号）", decisions.SAID, said,
                                             by=decisions.CODE, refs=[{"kind": LEARN, "id": lid}], t_ms=t,
                                             detail={"answer": how}, **where))
            memory.append(files, conn, [*recs, ledger.record(LEARN, lid, done, t)])
            r = questions(conn, lid)[0]
        memory.push(files, conn)
    app.catch_up()
    if how != NEVER:
        app.resend(q["conversation_id"], q["turn"], {"by": how, "learn_id": lid})
    return ledger.learn_obj(r)
