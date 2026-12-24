"""发不发云端：授权（docs/秘书后台.md「他本人的私事」）。他本人、家里人的私事分五类（../sensitive.py 的 TOPICS），每一类一条
授权（chat.consent，编号就是类），值只有三种：true 这类以后都发、false 这类不发、null 先问。没有记录就是 null。

  now()     这一刻的五条授权：给他看的、改的时候比的
  sendable()  这一刻照着能往外发的。网关、重答、./do 问 Gemini 发以前都看它，一轮里看的是发的那一刻的。记住的事里有一条还没看过
            （memory.unseen），开着的也不算开着：那一条里说没说别往外发还不知道
  put()     他亲手改一类：能写出 true 的只有这一处，只有三个入口调它：
              卡片上的按钮  answer()，PATCH /v1/learn/{id}
              App 的开关    choose()，PUT /v1/consent/{类}
              命令行        choose()，local-helper secretary consent 类 on|off|ask
  pause()   他写的、说的一句里说到发不发出去（sensitive 的 says_out、speaks，词认不出的问本机模型 hush）：说的那几类是 true 的
            变回 null，别的不动。不分正着说反着说，也没有 send 这个参数。记住的事（memory 的 append、heed）、对话（网关的 ask）、
            备忘和办事时随口说的（heard）都调它
每一版的 by 记着是谁改的（card、app、cli、line、talk、memo、errand）、指到哪儿；不抄他的原话：那一句彻底删了，这里不留。
读现在的值按 seq 取最后一版；最后一版被删了也不看以前的，当没定过。

  rounds()  以前的一轮里说的话带着哪几类私事。发出去的字也会出自以前各轮：不光是历史，还有从那几轮里记下的事、建的提醒、搜到的话。
            carried() 算一样东西出自的那几轮合起来带着哪几类；有一类此刻没开着、或者那一轮没认过，就不能照常发（网关的 _drawn）
网关认出一轮要发的有他的私事，照授权办；有没定过的类，这一轮先只在本机答。答完（入口 work 的收尾）：
  after()   写一条决定记录（point cloud：认出了哪几类、照哪条授权）；有要问的类，在这个对话里发一张卡片（chat.proactive，
            reason cloud，带 learn_id）和要他答的那一问（chat.learn，point cloud，topics：问的几类）
  answer()  他点了卡片上的一样：
              once    这次发：只这一轮发云端重答，授权不动
              always  这类以后都发：问的每一类 put(true)，再发这一轮
              never   这类不发：问的每一类 put(false)，这一轮的本机回答照旧
            重答在后台线程里（gateway.resend），发的那一刻再核一遍授权
  reopen()  没发成（云端出错、点了以后又收回了、答到一半入口重启）：卡片回到可以点的样子，写明上次没做成。这一轮用到的东西彻底删了：
            再点也不会发，卡片不回去，只写明为什么
  restarted()  入口启动时（recover 的事务里）：上次点了、还没答完的，记成 interrupted、reopen()。不替他补发
授权不写在记住的事那两个文件里。打开授权以前先读回那两个文件（_opening），读回了就照总账重写它们（memory.publish）：写不成另外告诉他，
授权已经记成了；总账没写成，什么都不算。
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from typing import Iterator

from psycopg import Connection

from .. import erase, sensitive
from ..blobstore import BlobStore
from ..ingest import LEDGER_LOCK
from ..projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from ..sensitive import TOPICS
from ..vision import BadAnswer
from . import CONSENT, CORRECTION, FACT, GATEWAY, HABIT, LEARN, MESSAGE, PROACTIVE, REMINDER, SERVER, SOURCE, corrections, decisions, ledger
from .rules import ONLY_CLICKS

log = logging.getLogger("local_helper.secretary")
ONCE, ALWAYS, NEVER = "once", "always", "never"
ANSWERS = tuple(decisions.CLOUD_ANSWERS)
TRIES = 3                   # 备忘里、办事时说的一段，问本机模型出错：当场再问，一共几次
QUESTION = "这个问题要把你的{topics}信息发给云端的大模型（名字换成代号），它答得更好。发吗？"
SPOKEN = {"line": "你写了一句说到发不发出去的话", "talk": "你在对话里说到发不发云端", "memo": "你在口述备忘里说到发不发云端",
          "errand": "你办事的时候说到发不发云端"}


# ───────────── 授权 ─────────────

def now(conn: Connection) -> dict[str, dict]:
    """五类此刻的授权，照 TOPICS 的先后：类 → {topic, name, send, wait, changed_ms, why, seq}。没定过：send、changed_ms、why 是 None，
    seq 是 0。send 不是布尔的一律当没定过。"""
    rows = {r["ext_id"]: r for r in conn.execute(
        "SELECT DISTINCT ON (ext_id) seq, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
        " ORDER BY ext_id, seq DESC", (SOURCE, CONSENT, SERVER))}
    out = {}
    for k, name in TOPICS.items():
        r = rows.get(k)
        p = r["payload"] if r else {}
        send = p.get("send")
        out[k] = {"topic": k, "name": name, "send": send if isinstance(send, bool) else None,
                  "wait": False, "changed_ms": ledger.ms(r["t_event"]) if p else None, "why": _why(conn, p["by"], p["send"], r["seq"]) if p else None,
                  "seq": r["seq"] if r else 0}
    return out


def sendable(conn: Connection) -> dict[str, dict]:
    """往外发以前看的授权。和 now 一样，只是记住的事里有一条还没看过时，开着的都当没开着（send None），标上 wait。"""
    from . import memory
    got = now(conn)
    if memory.unseen(conn):
        got |= {k: {**x, "send": None, "wait": True} for k, x in got.items() if x["send"] is True}
    return got


def _why(conn: Connection, by: dict, send: bool | None, seq: int) -> str:
    """这一版是怎么来的，给人看的一句。"""
    if by["by"] == "card":
        return f"你点了“{decisions.CLOUD_ANSWERS[ALWAYS if send else NEVER]}”"
    if by["by"] == "app":
        return "你在 App 里改的"
    if by["by"] == "cli":
        return "你用命令行改的"
    if by["by"] == "line":              # 停它的那一句，照停的时候的样子
        r = conn.execute("SELECT payload->>'line' AS line FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = %s AND seq < %s"
                         " ORDER BY seq DESC LIMIT 1", (SOURCE, [FACT, HABIT], by["memory_id"], seq)).fetchone()
        return f"你写了「{r['line']}」，所以先停了" if r and r["line"] else "你写了一句（已经彻底删了），所以先停了"
    return SPOKEN[by["by"]] + "，所以先停了"


def put(conn: Connection, blobs: BlobStore, max_bytes: int, topic: str, send: bool | None, by: dict, *, said: str, **where) -> None:
    """他亲手把一类定成 send（调用方在事务里）。和现在一样的不写。said：依据那一句（他点了什么）；where：决定记录属于哪个对话、哪一轮。"""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    if now(conn)[topic]["send"] is send:
        return
    t = ledger.now_ms()
    chose = {True: f"{sensitive.names([topic])}的事以后都发给云端（名字换成代号）", False: f"{sensitive.names([topic])}的事不发给云端，只在本机答",
             None: f"{sensitive.names([topic])}的事每次先问你发不发给云端"}[send]
    [_, _] = ledger.append(conn, blobs, SERVER, [
        ledger.record(CONSENT, topic, {"topic": topic, "send": send, "by": by, "t_ms": t}, t),
        decisions.record(decisions.CLOUD, chose, decisions.SAID, said, by=decisions.CODE, refs=[{"kind": CONSENT, "id": topic}],
                         detail={"topic": topic, "send": send}, t_ms=t, **{"conversation_id": None, **where})], max_bytes)


def stoppable(grants: dict[str, dict], topics: list[str], said_ms: int | None = None) -> list[str]:
    """topics 里他的一句话停得下来的：此刻开着的，说那句话（said_ms）以后他又亲手打开的不算。"""
    return [k for k in TOPICS if k in topics and grants[k]["send"] is True and (said_ms is None or grants[k]["changed_ms"] <= said_ms)]


def pause(conn: Connection, blobs: BlobStore, max_bytes: int, topics: list[str], by: dict, said_ms: int | None = None) -> list[str]:
    """他的一句话说到了发不发出去：topics 里此刻是 true 的变回先问（调用方在事务里）。返回停了哪几类。
    said_ms：这句话是什么时候说的（备忘、办事时说的过一会儿才读到）：那以后他又亲手打开的不停，他后来点的算数。"""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    stopped = stoppable(now(conn), topics, said_ms)
    if stopped:
        t = ledger.now_ms()
        recs = [ledger.record(CONSENT, k, {"topic": k, "send": None, "by": by, "t_ms": t}, t) for k in stopped]
        recs.append(decisions.record(
            decisions.CLOUD, f"{sensitive.names(stopped)}先不发给云端了，回到每次先问你", decisions.SELF,
            f"{SPOKEN[by['by']]}。话里的意思程序不猜，说到了就先停；{ONLY_CLICKS}", by=decisions.CODE, conversation_id=by.get("conversation_id"),
            turn=by.get("turn"), memory_id=by.get("memory_id"), refs=[{"kind": CONSENT, "id": k} for k in stopped], detail={"stopped": stopped}, t_ms=t))
        assert len(ledger.append(conn, blobs, SERVER, recs, max_bytes)) == len(recs)
    return stopped


def heard(app, said: list[tuple[str, int]], by: dict) -> Iterator[list[str]]:
    """备忘里、办事时他随口说的几段（说的话，说完的时刻；对话里的由网关认，Gateway.ask）：说到发不发云端的，那几类停下来。停一次给一次停了哪几类。
    词认得出的先停，不等本机模型；别的一段一段问它（sensitive.hush），要停的那几类没有一类开着就不用问。回答不成样子、只有问它才出错的（Entrance.asking）：当他说了。
    连不上：抛 ModelUnavailable，过会儿整个再来一遍，已经停了的不变。"""
    def stop(told: list[tuple[list[str], int]]) -> list[str]:
        with app.pool.connection() as conn, conn.transaction():
            got = {k for topics, t in told for k in pause(conn, app.ctx.blobs, app.s.max_batch_bytes, topics, by, t)}
        return [k for k in TOPICS if k in got]
    spoken = [(sensitive.speaks(text), text, t) for text, t in said]
    if stopped := stop([(topics, t) for topics, _, t in spoken if topics]):
        yield stopped
    for text, t in [(text, t) for topics, text, t in spoken if not topics]:
        topics = sensitive.topics_said(text)
        with app.pool.connection() as conn:
            if not stoppable(now(conn), topics, t):
                continue
        try:
            says = app.asking(lambda: sensitive.hush(app.ctx.vision, text), TRIES)
        except BadAnswer as e:
            log.warning("%s：%s", SPOKEN[by["by"]], e)
            says = True
        if says and (stopped := stop([(topics, t)])):
            yield stopped


def told(stopped: list[str]) -> str:
    """停了哪几类，说给他听的一句。"""
    return f"{sensitive.names(stopped)}先不发给云端了，回到每次先问你；{ONLY_CLICKS}"


@contextmanager
def _opening(files, wide: bool) -> Iterator[Connection]:
    """他亲手改授权用的连接（files：memory.Files）。要打开的（wide）：他写在文件里、还没读回的先读回，按先后算，他这一下在后；
    改完照总账重写那两个文件。不打开的用不着读文件，文件读不了也关得掉。"""
    from . import memory
    if not wide:
        with files.pool.connection() as conn:
            yield conn
        return
    with memory.locked(files.pool) as conn:
        memory.pull(files, conn)
        yield conn
        memory.publish(files, conn)


def choose(files, topic: str, send: bool | None, by: dict, said: str) -> dict:
    """他在 App、命令行里把一类改成 send。返回这一类现在的样子。files：memory.Files。"""
    with _opening(files, send is True) as conn, conn.transaction():
        put(conn, files.blobs, files.max_bytes, topic, send, by, said=said)
        return now(conn)[topic]


def obj(x: dict) -> dict:
    """App 看到的一类（GET / PUT /v1/consent）。"""
    return {k: x[k] for k in ("topic", "name", "send", "changed_ms", "why")}


# ───────────── 出自以前哪几轮 ─────────────

Round = tuple[str, int]             # （对话，第几轮）


def rounds(conn: Connection, which: set[Round]) -> dict[Round, list[str] | None]:
    """以前的几轮里他说的话，各带着哪几类私事：那一轮认出的。没配云端的时候说的是空的：没有扣不扣这回事，和别的资料一样，这一轮发以前照样认。
    没认过的（他说了别往外发、没走到认那一步、彻底删了）是 None：一个字都不能发。"""
    rows = {r["ext_id"]: r["payload"] for r in conn.execute(
        "SELECT DISTINCT ON (ext_id) ext_id, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND ext_id = ANY(%s) ORDER BY ext_id, t_captured DESC, seq DESC", (GW_SOURCE, TURN, GATEWAY, [f"{c}/{n}" for c, n in which]))}

    def has(p: dict) -> list[str] | None:
        return [] if p.get("no_cloud") else p["sensitive"]["found"] if p.get("sensitive") else None
    return {(c, n): has(rows.get(f"{c}/{n}", {})) for c, n in which}


def carried(conn: Connection, things: dict, here: Round) -> dict:
    """几样东西（things：哪一样 → 它出自的那几轮；说不清出自哪的是 None）各带着哪几类：哪一样 → 类；里面有一轮不能发的是 None。
    here：现在这一轮，不算以前的。"""
    of = rounds(conn, {r for x in things.values() if x is not None for r in x} - {here})

    def total(x: set[Round] | None) -> list[str] | None:
        got = None if x is None else [of[r] for r in x - {here}]
        return None if got is None or None in got else [k for k in TOPICS if any(k in g for g in got)]
    return {k: total(x) for k, x in things.items()}


def shut(topics: list[str] | None, grants: dict[str, dict]) -> bool:
    """带着这几类的一样东西（carried）此刻不能照常发：不能发的那几轮的，或者有一类没开着。"""
    return topics is None or any(grants[k]["send"] is not True for k in topics)


def told_in(e: dict) -> set[Round]:
    """记住的一条出自哪一轮。他亲手写的、改过的不算哪一轮的。"""
    return {(e["said_in"]["conversation_id"], e["said_in"]["turn"])} if e["said_in"] and e["origin"]["by"] == "said" else set()


def reminded_in(conn: Connection, ids: list[str]) -> dict[str, set[Round]]:
    """几条提醒的内容各出自哪几轮：建它的那一轮，在对话里改过它内容的那几轮。备忘里听出来的、命令行建的没有。"""
    out: dict[str, set[Round]] = {i: set() for i in ids}
    for r in conn.execute(
            "SELECT ext_id AS id, payload->>'conversation_id' AS conv, (payload->>'turn')::int AS turn FROM records WHERE source_id = %s AND kind = %s"
            " AND ext_id = ANY(%s) AND erased_by IS NULL UNION SELECT payload->>'reminder_id', payload->'where'->>'conversation_id',"
            " (payload->'where'->>'turn')::int FROM records WHERE source_id = %s AND kind = %s AND payload->>'reminder_id' = ANY(%s)"
            " AND payload->>'action' = %s AND erased_by IS NULL", (SOURCE, REMINDER, ids, SOURCE, CORRECTION, ids, corrections.REWORD)):
        if r["turn"] is not None:
            out[r["id"]].add((r["conv"], r["turn"]))
    return out


def found_in(conn: Connection, seqs: list[int]) -> dict[int, set[Round] | None]:
    """查到的资料（记录编号）里，秘书这一层记的各出自哪几轮：他对秘书说的话、提醒、秘书说的话（到点说的照那条提醒算；备忘、检查清单的不出自
    哪一轮；别的——问他的、说后台毛病的——里面可能引着他的话，说不清出自哪，None）。别的资料不在里面。"""
    rows = conn.execute("SELECT seq, kind, ext_id, payload FROM records WHERE seq = ANY(%s) AND source_id = %s AND kind = ANY(%s)",
                        (seqs, SOURCE, [MESSAGE, REMINDER, PROACTIVE])).fetchall()
    rid = {r["seq"]: r["ext_id"] if r["kind"] == REMINDER else r["payload"].get("reminder_id") for r in rows}
    of = reminded_in(conn, [x for x in rid.values() if x])

    def one(r: dict) -> set[Round] | None:
        if r["kind"] == MESSAGE:
            return {(r["payload"]["conversation_id"], r["payload"]["turn"])}
        return of[rid[r["seq"]]] if rid[r["seq"]] else set() if r["payload"].get("reason") in ("memo", "heartbeat") else None
    return {r["seq"]: one(r) for r in rows}


# ───────────── 卡片 ─────────────

def questions(conn: Connection, lid: str | None = None) -> list[dict]:
    """问过的发不发云端（chat.learn 的当前版本），先问的在前。lid：只要这一次。"""
    rows = conn.execute(
        "SELECT DISTINCT ON (ext_id) seq, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s"
        " AND device_id = %s AND erased_by IS NULL AND payload->>'point' = %s AND (%s::text IS NULL OR ext_id = %s)"
        " ORDER BY ext_id, seq DESC", (SOURCE, LEARN, SERVER, decisions.CLOUD, lid, lid)).fetchall()
    return sorted(rows, key=lambda r: r["payload"]["created_ms"])


def _decision(p: dict, sens: dict, *, message_id: str | None, t: int) -> dict:
    """这一轮认出了哪几类、照哪条授权办的。依据取最弱的一环：有要问的（没定过）是我自己定的，都定过的是你说的。"""
    refs = [{"kind": "gateway.turn", "id": f"{p['conversation']}/{p['turn']}"}, *({"kind": CONSENT, "id": k} for k in sens["rules"])]
    why = [f"认出这一轮要发的有你的{sensitive.seen(sens, p['codes'])}", *(f"{sensitive.names([k])}{r['why']}" for k, r in sens["rules"].items())]
    if sens["action"] == "cloud":
        chose, basis = "发给云端（名字换成代号）", decisions.SAID
    elif not sens["ask"]:
        chose, basis = "只在本机答，没发给云端", decisions.SELF if sens["wait"] else decisions.SAID
    else:
        chose, basis = f"这一轮只在本机答，先问你{sensitive.names(sens['ask'])}发不发", decisions.SELF
        why.append(f"你还没定{sensitive.names(sens['ask'])}发不发给云端：拿不准的先不发")
    if sens["wait"]:
        why.append(f"{sensitive.names(sens['wait'])}开着，可{sensitive.WAIT}")
    return decisions.record(decisions.CLOUD, chose, basis, "；".join(why), by=decisions.MODEL, conversation_id=p["conversation"],
                            turn=p["turn"], message_id=message_id, refs=refs,
                            detail={"found": sens["found"], "ask": sens["ask"], "wait": sens["wait"], "action": sens["action"]},
                            model=(p.get("models") or {}).get("local"), prompt=sens["prompt"], t_ms=t)


def after(app, conversation: str, turn: int) -> str | None:
    """一轮答完：认出了私事就写决定记录；有要问的类，发卡片。返回问的编号（没问是 None）。
    读那一轮到写之间有记录被彻底删了：抛 gateway.Stale，调用方重来；这一轮自己删了：抛 gateway.Erased。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        p = ledger.answered(conn, conversation, turn)["payload"]
    sens, t = p.get("sensitive"), ledger.now_ms()
    if p.get("stay"):
        app.write([decisions.record(decisions.CLOUD, "这一轮只在本机答，没发给云端", decisions.SAID if p["stay"] == "now" else decisions.SELF,
                                    sensitive.STAY[p["stay"]], by=decisions.CODE,
                                    conversation_id=conversation, turn=turn, refs=[{"kind": "gateway.turn", "id": f"{conversation}/{turn}"}], t_ms=t)],
                  since=since, conv=conversation)
        return None
    if not sens or not sens["found"]:
        return None
    if not sens["ask"]:
        app.write([_decision(p, sens, message_id=None, t=t)], since=since, conv=conversation)
        return None
    lid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    d = _decision(p, sens, message_id=mid, t=t)
    text = QUESTION.format(topics=sensitive.names(sens["ask"]))
    app.say(conversation, "cloud", text, text[:60], since=since, message_id=mid, push=False,
            extra={"learn_id": lid, "decision_id": d["payload"]["decision_id"]}, also=[d, ledger.record(LEARN, lid, {
                "learn_id": lid, "conversation_id": conversation, "turn": turn, "topics": sens["ask"],
                "line": "、".join(TOPICS[k] for k in sens["ask"]), "correction_id": None,
                "decision_id": d["payload"]["decision_id"], "point": decisions.CLOUD, "action": None, "status": "asked",
                "message_id": mid, "habit_id": None, "answered": None, "created_ms": t}, t)])
    return lid


def _card(conn: Connection, q: dict, note: str, t: int) -> list[dict]:
    """卡片上的那句话改成：问的话，加上 note（上次怎么没发成）。和现在一样的不写。"""
    r = ledger.head(conn, PROACTIVE, q["message_id"])
    text = QUESTION.format(topics=sensitive.names(q["topics"])) + note
    if r["payload"]["text"] == text:
        return []
    return [ledger.record(PROACTIVE, q["message_id"], {**r["payload"], "text": text, "summary": text[:60],
                                                       "created_ms": r["payload"].get("created_ms") or ledger.ms(r["t_event"])}, t)]


def answer(app, lid: str, how: str, device_id: str) -> dict:
    """他点了卡片上的一样（how：once、always、never）。同一样又来一次：这一轮有了云端的回答、正在重答，原样返回；没有的再发一次，
    算原来那一下的（那以后收回了就不发），什么都不多写。点过别的：Answered；彻底删了：memory.Gone。"""
    from . import memory
    from .learn import Answered
    max_bytes = app.s.max_batch_bytes
    with _opening(app.memory_files(), how == ALWAYS) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        rows = questions(conn, lid)
        if not rows:
            raise memory.Gone(lid)
        q, t = rows[0]["payload"], ledger.now_ms()
        conv, turn = q["conversation_id"], q["turn"]
        if q["status"] not in ("asked", how):
            raise Answered(lid)
        if q["status"] == how:
            if how == NEVER or (conv, turn) in app.resending or ledger.turn_head(conn, conv, turn)["payload"]["answered_by"] == "cloud":
                return ledger.learn_obj(rows[0])
        else:
            said = f"我问你发不发，你点了“{decisions.CLOUD_ANSWERS[how]}”"
            where = {"conversation_id": conv, "turn": turn, "message_id": q["message_id"]}
            done, recs = {**q, "status": how, "answered": {"device_id": device_id, "t_ms": t}}, _card(conn, q, "", t)
            if how != ONCE:
                for k in q["topics"]:
                    put(conn, app.ctx.blobs, max_bytes, k, how == ALWAYS, {"by": "card", "learn_id": lid, "device_id": device_id}, said=said, **where)
                done["line"] = "、".join(TOPICS[k] for k in q["topics"]) + ("的事以后都发给云端（名字换成代号）" if how == ALWAYS else "的事不发给云端，只在本机答")
            if how != NEVER:
                recs.append(decisions.record(decisions.CLOUD, "这一轮发给云端重答（名字换成代号）", decisions.SAID, said, by=decisions.CODE,
                                             refs=[{"kind": LEARN, "id": lid}], t_ms=t, detail={"answer": how}, **where))
            ledger.append(conn, app.ctx.blobs, SERVER, [*recs, ledger.record(LEARN, lid, done, t)], max_bytes)
        r = questions(conn, lid)[0]
    app.catch_up()
    if how != NEVER:
        app.resend(conv, turn, {"by": how, "learn_id": lid, "topics": q["topics"], "seq": r["seq"]})
    return ledger.learn_obj(r)


# ───────────── 没发成 ─────────────

def reopen(app, conn: Connection, lid: str) -> None:
    """点了发、没发成（调用方在事务里、拿着收件的锁）：卡片回到可以点的样子，写明上次没做成。因为里面还有没开着的
    别的类才没发的：卡片把那几类也写上一起问，他再点就是连它们一起点的。用到的东西彻底删了、再点也不会发的（gone）：只写明为什么。
    这一轮已经有云端的回答、卡片已经删了：不动。"""
    rows = questions(conn, lid)
    if not rows or rows[0]["payload"]["status"] not in (ONCE, ALWAYS):
        return
    q = rows[0]["payload"]
    p, t = ledger.turn_head(conn, q["conversation_id"], q["turn"])["payload"], ledger.now_ms()
    if p["answered_by"] == "cloud":
        return
    resent = p.get("resent") or {}
    if resent.get("state") == "gone":
        if card := _card(conn, q, f"\n没有重答：{resent['why']}。", t):
            ledger.append(conn, app.ctx.blobs, SERVER, card, app.s.max_batch_bytes)
        return
    back = resent.get("back", [])
    q = {**q, "topics": [k for k in TOPICS if k in q["topics"] or k in back]}
    note = f"\n上次点了“{decisions.CLOUD_ANSWERS[q['status']]}”，没做成：{lost(p.get('resent'))}。这一轮现在是本机的回答，要发再点一次。"
    ledger.append(conn, app.ctx.blobs, SERVER, [*_card(conn, q, note, t), ledger.record(LEARN, lid, {
        **q, "status": "asked", "answered": None, "line": "、".join(TOPICS[k] for k in q["topics"])}, t)], app.s.max_batch_bytes)


def lost(resent: dict | None) -> str:
    """重答没成的原因，一句（resent：网关记的，gateway.resend）。出的错只说是哪一头的：这一句写进对话里，错误的原文里可能有别的字。"""
    state = (resent or {}).get("state")
    if state == "withdrawn":
        return f"没有发，{resent['why']}"
    if state == "failed" and resent["error_code"] == "dictionary":
        return "词典文件读不了，不知道哪些名字要换成代号，没有发"
    if state == "failed":
        return "出错了（" + ("云端没答，或者没好好答完" if resent["error_code"] == "cloud" else "是这边的程序") + "）"
    return "还没答完后台就重启了" if state == "interrupted" else "出错了，没发出去"


def restarted(app, conn: Connection) -> int:
    """入口启动时（recover，调用方在事务里、拿着收件的锁）：上次点了发、没答完的，那一轮记成 interrupted，卡片回到可以点的样子。什么都不发。
    两样都看：写着 sending 的每一轮（卡片可能单独删了）；点过了、连 sending 都没写成的卡片（那一轮的最后一版比点的那一下早）。
    返回断在半路的有几轮。"""
    def cut(h: dict, resent: dict) -> None:
        p = {**h["payload"], "resent": {**resent, "state": "interrupted"}}
        ledger.append(conn, app.ctx.blobs, GATEWAY, [ledger.record(TURN, h["ext_id"], p, ledger.ms(h["t_event"]), source=GW_SOURCE)],
                      app.s.max_batch_bytes)
    halfway = conn.execute(
        "SELECT * FROM (SELECT DISTINCT ON (ext_id) ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
        " AND erased_by IS NULL ORDER BY ext_id, t_captured DESC, seq DESC) t WHERE payload->'resent'->>'state' = 'sending'",
        (GW_SOURCE, TURN, GATEWAY)).fetchall()
    for h in halfway:
        cut(h, h["payload"]["resent"])
    n = len(halfway)
    for r in questions(conn):
        q = r["payload"]
        if q["status"] not in (ONCE, ALWAYS):
            continue
        h = ledger.turn_head(conn, q["conversation_id"], q["turn"])
        if h["payload"]["answered_by"] == "cloud":
            continue
        if h["seq"] < r["seq"]:
            cut(h, {"by": q["status"], "learn_id": r["ext_id"]})
            n += 1
        reopen(app, conn, r["ext_id"])
    return n
