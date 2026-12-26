"""发不发云端：授权（docs/秘书后台.md「他本人的私事」）。他本人、家里人的私事分五类（../sensitive.py 的 TOPICS），每一类一条
授权（chat.consent，编号就是类），值只有三种：true 这类以后都发、false 这类不发、null 先问。没有记录就是 null。

  now()     这一刻的五条授权：给他看的、改的时候比的
  sendable()  这一刻照着能往外发的。网关、重答、./do 问 Gemini 发以前都看它，一轮里看的是发的那一刻的。他写在那两个文件、检查清单里的话这会儿还不全知道
            （waiting：有一个文件没读成，或者有一条、一行还没看过），开着的也不算开着：里面说没说别往外发还不知道
  put()     他亲手改一类：能写出 true 的只有这一处，只有三个入口调它：
              卡片上的按钮  answer()，PATCH /v1/learn/{id}
              App 的开关    choose()，PUT /v1/consent/{类}
              命令行        choose()，local-helper secretary consent 类 on|off|ask
  pause()   只有收紧能力。暂停把打开的类改为每次先问，明确拒绝保留。待核实只写限发凭据，不改原授权。
            每个相关类分别比较限制、授权与一次性点击的序号。只有用户后来的可信设置或针对该次请求的确认能解除。
每一版的 by 记着是谁改的（card、app、cli、line、talk、memo、errand、check、typed）、指到哪儿；不抄他的原话：那一句彻底删了，这里不留。
读现在的值按 seq 取最后一版；最后一版被删了也不看以前的，当没定过。

出处：可能要发出去的每一样东西，都说得出自己出自哪里（Source）：对话的一轮、办的一件事、一条口述备忘、在别处打的一句（检查清单上的一行也是）、用过的资料。出处里有一处这会儿
不能发（他说过别往外发、彻底删了），它就不能发；说不清的、没认过的，不能发。
  told_in()、reminded_in()、found_in()、corrected()、origin()  记住的一条、提醒、查到的资料、一处更正、一轮要发的那一份，各出自哪里
  drawn()、recalled()、given()  给模型看过的几样资料、几条记住的事：它写出来的东西就出自它们，和它们自己的出处。字里引着的一条也一样
  carried() 几样东西照出处各带着哪几类私事，不能发的是 None；shut() 照这一刻的授权能不能照常发；held() 哪几样此刻不能
  offer()   后台几步（筛提醒、找跟进、到点问、看清单、备忘、记住）给模型看哪几条：此刻不能发的，他的话里提到了才给。不相干的也给，写出来的就都
            跟着它不能发了
  secrets() 他说过别往外说的每一句，在哪儿说的。名单只有这一份：ever()（问 Gemini 以前弹不弹框）、别往外说的一查（kept.py）都用它
  banner()  推送的横幅上写哪一句：出自他说过别往外说的，不写内容。推的时候经 kept.banner，一轮的回答再看一遍字
  pack()    出处写进记录里的样子
网关认出一轮要发的有他的私事，照授权办；有没定过的类，这一轮先只在本机答。答完（入口 work 的收尾）：
  after()   写一条决定记录（point cloud：认出了哪几类、照哪条授权）；有要问的类，在这个对话里发一张卡片（chat.proactive，
            reason cloud，带 learn_id）和要他答的那一问（chat.learn，point cloud，topics：问的几类）
  answer()  他点了卡片上的一样。只管他看到的那几类（seen）：卡片现在问的不是这几类（Changed），什么都不写、不发，给他看现在的：
              once    这次发：只这一轮发云端重答，授权不动
              always  这类以后都发：问的每一类 put(true)，再发这一轮
              never   这类不发：问的每一类 put(false)，这一轮的本机回答照旧
            重答在后台线程里（gateway.resend），发的那一刻再核一遍授权
  reopen()  没发成（云端出错、点了以后又收回了、答到一半入口重启）：卡片回到可以点的样子，写明上次没做成。这一轮用到的东西彻底删了：
            再点也不会发，卡片不回去，只写明为什么
  restarted()  入口启动时（recover 的事务里）：上次点了、还没答完的，记成 interrupted、reopen()。不替他补发
  untold()     入口启动时，restarted 以后：点过的、结果还没告诉他的那几轮
授权不写在记住的事那两个文件里。打开授权以前先读回那两个文件（_opening），读回了就照总账重写它们（memory.publish）：写不成另外告诉他，
授权已经记成了；总账没写成，什么都不算。
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from typing import Callable, Iterator, get_args
from urllib.parse import unquote_plus, urlsplit

from psycopg import Connection

from .. import erase, sensitive
from ..blobstore import BlobStore
from ..contracts import Conflict, Privacy
from ..errors import where
from ..ingest import LEDGER_LOCK
from ..projections import errand
from ..projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from ..projections.screen import FRAME
from ..sensitive import TOPICS
from ..inference import BadAnswer, ModelUnavailable
from . import (AUDIT_CHECK, AUDIT_MEMO, AUDIT_REMEMBER, AUDIT_TYPED, CHECKLIST, CONSENT, CORRECTION, FACT, GATEWAY, HABIT, LEARN, MESSAGE, PROACTIVE, REMINDER, SERVER, SOURCE, VOICE_MEMO,
               authority, decisions, inputs, ledger, own_window, phrase, title_parts)
from .plain import mentions

log = logging.getLogger("local_helper.secretary")
ONCE, ALWAYS, NEVER = "once", "always", "never"
ANSWERS = tuple(decisions.CLOUD_ANSWERS)
TRIES = 3                   # 备忘里、办事时说的一段，问本机模型没问成：当场再问，一共几次
QUESTION = "这个问题要把你的{topics}信息发给云端的大模型（名字换成代号），它答得更好。发吗？"
NOT_RESENT = "你点了发的那一轮没重答成，现在还是本机的回答。打开看看。"          # 点了发、没重答成：推送的那一句，Mac 上弹出来的也是
SPOKEN = {"line": "你写了一句说到发不发出去的话", "talk": "你在对话里说到发不发云端", "memo": "你在口述备忘里说到发不发云端",
          "errand": "你办事的时候说到发不发云端", "check": "你在检查清单里写到发不发云端", "typed": "你打的一句话里说到发不发云端"}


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
                  "wait": None, "changed_ms": ledger.ms(r["t_event"]) if p else None, "why": _why(conn, p, r["seq"]) if p else None,
                  "seq": r["seq"] if r else 0}
        hold = rows.get("review/" + k)
        if hold and hold["seq"] > out[k]["seq"] and out[k]["send"] is not False:
            out[k].update(wait=sensitive.WAIT_REVIEW, review_seq=hold["seq"])
    return out


def waiting(conn: Connection, unread: list[str], after: int = 0) -> str | None:
    """他写下的话这会儿还不全知道的，为什么（一句）：那两个文件、检查清单有没读成的（unread：memory.unread、checklist.unread 给的文件名），记住的事里有一条
    （memory.unseen）、清单上有一行（unheard_lines）还没看过。after：只看总账这一行以后写的。全知道是 None。"""
    from . import memory
    return (sensitive.UNREAD.format(files="、".join(unread)) if unread else sensitive.WAIT if memory.unseen(conn, after)
            else sensitive.WAIT_LIST if unheard_lines(conn, after)
            else sensitive.WAIT_TYPED if _pending_typed(conn, after) else None)


def sendable(conn: Connection, unread: list[str]) -> dict[str, dict]:
    """往外发以前看的授权。和 now 一样，只是他写下的话还不全知道时（waiting），开着的都当没开着：send None，wait 写着为什么。"""
    got = now(conn)
    why = waiting(conn, unread)
    for row in got.values():
        if row["wait"]:
            row.update(send=None, seq=row["review_seq"])
        elif why and row["send"] is True:
            row.update(send=None, wait=why)
    return got


def _why(conn: Connection, p: dict, seq: int) -> str:
    """这一版（p 是它的内容）是怎么来的，给人看的一句。"""
    by, send = p["by"], p["send"]
    if by["by"] == "card":
        return f"你点了“{decisions.CLOUD_ANSWERS[ALWAYS if send else NEVER]}”"
    if by["by"] == "app":
        return "你在 App 里改的"
    if by["by"] == "cli":
        return "你用命令行改的"
    then = "照旧不发" if send is False else "所以开着的都先停了" if p.get("was", True) else "照旧每次先问你"      # was：说这句话以前开没开着；没写的是停了才写的那一版
    if by["by"] == "line":              # 说到它的那一句，照那时候的样子
        r = conn.execute("SELECT payload->>'line' AS line FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = %s AND seq < %s"
                         " ORDER BY seq DESC LIMIT 1", (SOURCE, [FACT, HABIT], by["memory_id"], seq)).fetchone()
        return f"你写了「{r['line']}」，{then}" if r and r["line"] else f"你写了一句（已经彻底删了），{then}"
    if by.get("signed"):
        return f"你随消息明确暂停了这一类，{then}"
    return f"{SPOKEN[by['by']]}，{then}"


def put(conn: Connection, blobs: BlobStore, max_bytes: int, topic: str, send: bool | None, by: dict, *, said: str, **where) -> None:
    """他亲手把一类定成 send（调用方在事务里）。和现在一样的不写。said：依据那一句（他点了什么）；where：决定记录属于哪个对话、哪一轮。"""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    if by["by"] == "app":
        authority.device(conn, by.get("device_id"))
    previous = now(conn)[topic]
    if previous["send"] is send and not previous["wait"]:
        return
    t = ledger.now_ms()
    chose = {True: f"{sensitive.names([topic])}的事以后都发给云端（名字换成代号）", False: f"{sensitive.names([topic])}的事不发给云端，只在本机答",
             None: f"{sensitive.names([topic])}的事每次先问你发不发给云端"}[send]
    [_, _] = ledger.append(conn, blobs, SERVER, [
        ledger.record(CONSENT, topic, {"topic": topic, "send": send, "by": by, "t_ms": t}, t),
        decisions.record(decisions.CLOUD, chose, decisions.SAID, said, by=decisions.CODE, refs=[{"kind": CONSENT, "id": topic}],
                         detail={"topic": topic, "send": send}, t_ms=t, **{"conversation_id": None, **where})], max_bytes)


def pause(conn: Connection, blobs: BlobStore, max_bytes: int, by: dict, said_ms: int | None = None, *,
          topics=(), review=False) -> list[str]:
    """Only restrictive events. A review never replaces a grant or an explicit refusal.

    A later signed choice supersedes a hold for that topic only. A hold also
    invalidates older one-shot tickets, including on currently undecided topics.
    """
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    have, t = now(conn), ledger.now_ms()
    told = [k for k in TOPICS if (not topics or k in topics)
            and (said_ms is None or (have[k]["changed_ms"] or 0) <= said_ms)]
    if review:
        # Keep only the provenance and sequence fence. No duplicate private text.
        pending = [ledger.record(CONSENT, "review/" + k, {"topic": k, "by": by, "t_ms": t}, t)
                   for k in told if have[k]["send"] is not False and not have[k]["wait"]]
        if pending:
            ledger.append(conn, blobs, SERVER, pending, max_bytes)
        return []
    stopped = [k for k in told if have[k]["send"] is True]
    recs = [ledger.record(CONSENT, k, {"topic": k, "send": False if have[k]["send"] is False else None, "was": have[k]["send"], "by": by, "t_ms": t}, t) for k in told]
    if stopped:
        recs.append(decisions.record(
            decisions.CLOUD, f"{sensitive.names(stopped)}先不发给云端了，回到每次先问你", decisions.SELF,
            f"{SPOKEN[by['by']]}。{sensitive.ALL_STOP}", by=decisions.CODE, conversation_id=by.get("conversation_id"),
            turn=by.get("turn"), memory_id=by.get("memory_id"), refs=[{"kind": CONSENT, "id": k} for k in stopped], detail={"stopped": stopped}, t_ms=t))
    if recs:
        assert len(ledger.append(conn, blobs, SERVER, recs, max_bytes)) == len(recs)
    return stopped


def heard(app, said: list[tuple[str, int]], by: dict, paused: Callable[[list[str]], None],
          *, verify: Callable[[Connection], None] | None = None) -> bool:
    """Screen trusted input once. An unreadable response cannot release a pending disclosure."""
    def restrict(t, decision):
        with app.pool.connection() as conn, conn.transaction():
            if verify:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
                verify(conn)
            stopped = pause(conn, app.ctx.blobs, app.s.max_batch_bytes, by, t,
                            topics=decision.topics, review=decision.action == "review")
        if stopped:
            paused(stopped)

    stay = False
    for text, t in said:
        source = inputs.read(text)
        stay |= bool(source.references)
        if not source.user.strip():
            continue
        try:
            decision = app.asking(lambda: sensitive.assess(app.assistant, source.user), TRIES)
        except BadAnswer as e:
            log.warning("%s：%s", SPOKEN[by["by"]], where(e))
            decision = Privacy.unresolved()
        except ModelUnavailable:
            restrict(t, Privacy.unresolved())
            raise
        stay |= decision.private
        if decision.target == "cloud":
            restrict(t, decision)
    return stay


def typed(conn: Connection, blobs: BlobStore, max_bytes: int, what: Typed) -> None:
    """Hold unreviewed input in the same transaction as its source. No text is copied."""
    assert ledger.append(conn, blobs, SERVER, [_noted(what, None)], max_bytes)


def _noted(what: Typed, stay: bool | None, **more) -> dict:
    """打的一句认过了：留底（audit.typed）。不抄那一句，它在总账里另有一条。检查清单上的一行读到就写，还没认的 stay 是 None，另写几样（more，on_list），里面有那几个字。"""
    return ledger.record(AUDIT_TYPED, f"{what.kind}/{what.id}", {"kind": what.kind, "id": what.id, "stay": stay, "prompt": sensitive.HUSH_VERSION, **more}, ledger.now_ms())


# 他打的字在总账的哪几种记录里：App 里取消提醒写的原因，名字那一问「改一下再记」的一句，命令行建的提醒（头一版的字；以后在对话里改的，那一轮另认）
_TYPED = ("(SELECT DISTINCT ON (kind, ext_id) seq, kind, ext_id, t_event, payload->>(CASE kind WHEN %(fix)s THEN 'reason' WHEN %(learn)s THEN 'line' ELSE 'text' END) AS text"
          " FROM records WHERE source_id = %(source)s AND erased_by IS NULL AND (kind = %(fix)s AND payload->'where'->>'by' = 'app' AND payload->>'reason' IS NOT NULL"
          " OR kind = %(learn)s AND payload->>'point' = %(name)s AND payload->>'status' = 'edited'"
          " OR kind = %(reminder)s AND payload->'seen'->'typed' @> jsonb_build_array(jsonb_build_array(kind, ext_id))) ORDER BY kind, ext_id, seq) t")
_STAY = ("(SELECT NULLIF(a.payload->'stay', 'null'::jsonb) FROM records a WHERE a.source_id = %(source)s AND a.kind = %(audit)s AND a.device_id = %(server)s AND a.ext_id = t.kind || '/' || t.ext_id"
         " AND a.erased_by IS NULL ORDER BY a.seq DESC LIMIT 1)")
_IN = {"source": SOURCE, "server": SERVER, "audit": AUDIT_TYPED, "fix": CORRECTION, "learn": LEARN, "reminder": REMINDER, "name": decisions.NAME}


def _pending_typed(conn, after):
    return conn.execute(
        "SELECT 1 FROM (SELECT DISTINCT ON (ext_id) payload FROM records WHERE source_id=%s AND kind=%s"
        " AND device_id=%s AND erased_by IS NULL AND seq>%s ORDER BY ext_id, seq DESC) a"
        " WHERE payload->'stay' = 'null'::jsonb AND payload->>'kind'<>%s LIMIT 1",
        (SOURCE, AUDIT_TYPED, SERVER, after, CHECKLIST)).fetchone() is not None


def unheard(app) -> dict | None:
    """他打的、还没认过的头一句，带上读它以前总账的最大编号（since）。"""
    with app.pool.connection() as conn:
        since = erase.ledger_top(conn)
        r = conn.execute(f"SELECT * FROM {_TYPED} WHERE {_STAY} IS NULL ORDER BY seq LIMIT 1", _IN).fetchone()
    return r and {**r, "since": since}


def listen(app, r: dict) -> None:
    """后台认他打的一句（unheard）：和备忘、办事时说的一样认（heard），答案写成留底。本地模型连不上：抛 ModelUnavailable，过会儿再来。"""
    what = Typed(r["kind"], r["ext_id"])
    def verify(conn):
        if not conn.execute("SELECT 1 FROM records WHERE seq=%s AND erased_by IS NULL", (r["seq"],)).fetchone():
            from ..gateway import Erased
            raise Erased(what.id)
    stay = heard(app, [(r["text"], ledger.ms(r["t_event"]))], {"by": "typed", "kind": what.kind, "id": what.id},
                 lambda stopped: None, verify=verify)
    app.write([_noted(what, stay)], since=r["since"])


def _lines(conn: Connection) -> dict[str, dict]:
    """读到过的清单上的每一行（编号 → 留底最后一版，seq：总账里的编号；gone：这会儿不在清单上）。"""
    return {r["payload"]["id"]: {**r["payload"], "seq": r["seq"]} for r in conn.execute(
        "SELECT DISTINCT ON (ext_id) seq, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND payload->>'kind' = %s"
        " AND erased_by IS NULL ORDER BY ext_id, seq DESC", (SOURCE, AUDIT_TYPED, SERVER, CHECKLIST))}


def _counted(conn: Connection) -> dict[str, dict]:
    """清单上读到过的、算他说过的每一行：去掉了的，认过的照样算，还没认就去掉的不算。"""
    return {i: p for i, p in _lines(conn).items() if p["stay"] is not None or not p["gone"]}


def judged_before(conn: Connection) -> list[dict]:
    """入口启动时：2026-12-25 以前的版本认清单上的一行，答案写在看它的留底里（audit.check 的 stay，那几个字是 item）。补记成一行一条，答案照旧：
    不重新问，不算他又说了一遍（授权不动），后来去掉了的一行也还算。补过的、补了以后彻底删了的不再补。"""
    return [_noted(Typed(CHECKLIST, p["item_id"]), p["stay"], line=p["item"], was=p["was"], said_ms=ledger.ms(r["t_event"]), gone=False) for r in conn.execute(
        "SELECT DISTINCT ON (payload->>'item_id') payload, t_event FROM records c WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'stay' IS NOT NULL AND NOT EXISTS (SELECT 1 FROM records t WHERE t.source_id = %s AND t.kind = %s AND t.ext_id = %s || '/' || (c.payload->>'item_id'))"
        " ORDER BY payload->>'item_id', seq DESC", (SOURCE, AUDIT_CHECK, SERVER, SOURCE, AUDIT_TYPED, CHECKLIST)) for p in [r["payload"]]]


def unheard_lines(conn: Connection, after: int = 0) -> set[str]:
    """清单上读到了、还没认完的几行。after：只看总账这一行以后读到的。"""
    return {k for k, p in _lines(conn).items() if p["stay"] is None and not p["gone"] and p["seq"] > after}


def on_list(files, items: list, before: Callable[[Connection, object], list[str]], wrote: int) -> None:
    """新写和重新添加的行均在本机等待核实。旧版 stay 只保护原来源，不能替用户更改权限。
    before：一行改字以前是哪几行（was），补上别往外说的，照着以前那几行说的也算。
    那几个字一起记下（line），以后每一版照抄：文件里去掉了、改了，别往外说的一查（kept.py）还拿它比。总账里就有了他的字，删除认得它（erase._window）。
    不在清单上了的记下来（gone）：认过的照旧算数，还没认的不用认了（_counted）。重新添加时用新来源的时间。"""
    here = {x.id: x for x in items}

    def changed(conn: Connection) -> tuple[list[tuple], list[dict]]:
        known = _lines(conn)
        return [(x, known.get(i)) for i, x in here.items() if i not in known or known[i]["gone"]], [p for i, p in known.items() if not p["gone"] and i not in here]
    with files.pool.connection() as conn:
        if not any(changed(conn)):
            return
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))       # 几处同时读到：先后来，一行只记一次
            new, left = changed(conn)
            recs = [_noted(Typed(CHECKLIST, x.id), None, line=x.what, was=list(dict.fromkeys(before(conn, x) + (old["was"] if old else []))), said_ms=wrote, gone=False) for x, old in new]
            recs += [_noted(Typed(CHECKLIST, p["id"]), p["stay"], line=p["line"], was=p["was"], said_ms=p["said_ms"], gone=True) for p in left]
            if recs:
                assert len(ledger.append(conn, files.blobs, SERVER, recs, files.max_bytes)) == len(recs)


def line(app, id: str, what: str) -> bool:
    """清单上读到过的一行说没说别往外发：认过的照那时的答案；还没认的现在认（heard，算他写下那会儿说的），记下来。只是说到了发给谁的，也算说了。
    连不上本机模型：抛 ModelUnavailable，还是没认。读到以后这一行彻底删了（认的那几秒里也是）：什么都不写，抛 Erased；还在清单上的，下一次读到再记。"""
    from ..gateway import Erased
    with app.line_lock:                              # 后台和看清单的碰到同一行：等先来的那个认完
        with app.pool.connection() as conn:
            since = erase.ledger_top(conn)
            p = _lines(conn).get(id)
        if p is None:
            raise Erased(id)
        if p["stay"] is not None:
            return p["stay"]
        if what != p["line"]:
            raise Erased(id)
        def verify(conn):
            if _lines(conn).get(id) != p:
                raise Erased(id)
        stay = heard(app, [(p["line"], p["said_ms"])], {"by": "check"}, lambda stopped: None, verify=verify)
        app.write([_noted(Typed(CHECKLIST, id), stay, line=p["line"], was=p["was"], said_ms=p["said_ms"], gone=False)], since=since)
        return stay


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
    visible = {k: x[k] for k in ("topic", "name", "send", "changed_ms", "why")}
    if x.get("wait"):
        visible.update(send=None, why=x["wait"])
    return visible


# ───────────── 出处 ─────────────
# 可能要发出去的每一样东西，都说得出自己出自哪里。出处里有一处这会儿不能发，它就不能发；说不清的，不能发。只在这里判，别处只问。

Round = tuple[str, int]             # 对话的一轮：（对话，第几轮），他在这一轮里说的话


@dataclass(frozen=True)
class Errand:
    """办的一件事。"""
    id: str


@dataclass(frozen=True)
class Memo:
    """一条口述备忘。"""
    source: str
    ext_id: str


@dataclass(frozen=True)
class Typed:
    """他在别处打的一句：在总账里的哪一条（_TYPED）；检查清单上的一行（CHECKLIST）：它的编号，改了字的是新的一行。"""
    kind: str
    id: str


@dataclass(frozen=True)
class Used:
    """用过的一样资料：网关 found 里的一项，用它的时候总账写到哪一行（since）。那以后它彻底删了，出自它的就不能再发。记住的一条（chat.fact、
    chat.habit），seq 是用的那一版：他在里面自己写着别往外说的，也不能（written）。"""
    kind: str
    seq: int | None
    t: str
    since: int


class Mark(Enum):
    UNCLEAR = "unclear"        # 说不清出自哪里
    LOST = "lost"              # 出自的一样彻底删了


UNCLEAR, LOST = Mark
Told = Errand | Memo | Typed          # 对话以外他说的话：说没说别往外发，后台认完记在留底里（_judged）
Source = Round | Told | Used | Mark


def pack(sources: set[Source]) -> dict:
    """出处写进记录里的样子（一轮的 from，记住的事、提醒、主动消息、“以后都这样吗”的 seen）：几种各一串（检查清单上的一行另是一串 checks），说不清的、删了的另写在 marks 里，认得出的照样留着。
    没有这一项的（以前写的），说不清。同一样资料用过几次的，只写最早的一次：那以后删了的都算。
    两个 PATCH 接口带的 seen（answer、memory.edit：他在屏幕上看到的那一句）是另一样东西。"""
    def of(kind: type) -> list:
        return sorted((x for x in sources if isinstance(x, kind)), key=repr)
    first = {(x.kind, x.seq, x.t): x for x in sorted(of(Used), key=lambda x: -x.since)}
    return {"turns": [list(x) for x in of(tuple)], "errands": [x.id for x in of(Errand)], "memos": [[x.source, x.ext_id] for x in of(Memo)],
            "checks": [x.id for x in of(Typed) if x.kind == CHECKLIST], "typed": [[x.kind, x.id] for x in of(Typed) if x.kind != CHECKLIST], "used": [asdict(x) for x in sorted(first.values(), key=repr)],
            "marks": [x.value for x in of(Mark)]}


def unpack(seen: dict | None) -> set[Source]:
    """pack 写的读回来。有一串不认识、里面又写着东西的（别的版本写的），也是说不清。"""
    if seen is None or any(v for k, v in seen.items() if k not in pack(set())):
        return {UNCLEAR}
    return {*((c, n) for c, n in seen["turns"]), *map(Errand, seen["errands"]), *(Memo(*x) for x in seen["memos"]),
            *(Typed(*x) for x in seen["typed"]), *(Typed(CHECKLIST, i) for i in seen["checks"]), *(Used(**x) for x in seen["used"]), *map(Mark, seen["marks"])}


def born(origin: dict) -> set[Source]:
    """记住的一条照它的 origin 出自哪里：他在对话里说的，那一轮；办事时说的，那件事；他亲手写的，没有出处。别的说不清。"""
    if origin["by"] == "said":
        return {Errand(origin["errand"]["id"])} if origin.get("errand") else {(origin["conversation_id"], origin["turn"])}
    return set() if origin["by"] == "written" else {UNCLEAR}


def told_in(e: dict) -> set[Source]:
    """记住的一条出自哪里：seen（memory.new、version 写的，只加不换）；没有这一项的照 origin 算。"""
    return unpack(e["seen"]) if "seen" in e else born(e["origin"])


def reminded_in(conn: Connection, ids: list[str]) -> dict[str, set[Source]]:
    """几条提醒现在的样子各出自哪里：建的时候写的 seen，在对话里改过它的每一轮都加在里面（correct.py）。没写的、彻底删了的，说不清。"""
    return _latest(conn, REMINDER, ids)


def _latest(conn: Connection, kind: str, ids: list[str]) -> dict[str, set[Source]]:
    """几条提醒、秘书说的话（kind），最后一版的 seen。以后的版本只往里加、不减：照它算，以前哪一版的字都管得住。"""
    out: dict[str, set[Source]] = {i: {UNCLEAR} for i in ids}
    for r in conn.execute("SELECT DISTINCT ON (ext_id) ext_id, payload->'seen' AS seen FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s)"
                          " AND erased_by IS NULL ORDER BY ext_id, t_captured DESC, seq DESC", (SOURCE, kind, ids)).fetchall():
        out[r["ext_id"]] = unpack(r["seen"])
    return out


def corrected(conn: Connection, c: dict, since: int) -> set[Source]:
    """一处更正（corrections.py）里的话出自哪里：他在 App 里写的原因；改的那条提醒的出处；改的那一条记住的事，它自己（写着更正里引的那一句的最后一版）和它的出处；
    在对话里改的，加上那一轮。改的那一条彻底删了的，说不清。since 同 drawn。"""
    target, w = c["target"], c["where"]
    said = {(w["conversation_id"], w["turn"])} if w["by"] == "chat" else {Typed(CORRECTION, c["correction_id"])} if c["reason"] else set()
    if target["kind"] == REMINDER:
        return said | reminded_in(conn, [target["id"]])[target["id"]]
    r = conn.execute("SELECT seq, kind, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND device_id = %s"
                     " AND erased_by IS NULL AND payload->>'line' = %s ORDER BY seq DESC LIMIT 1", (SOURCE, target["kind"], target["id"], SERVER, target["line"])).fetchone()
    return said | (recalled([ledger.memory_entry(r)], since) if r else {UNCLEAR})


def ref(r: dict) -> dict:
    """总账里的一行是哪一样东西，写成网关 found 里的样子。"""
    return {"kind": r["kind"], "seq": r["seq"], "t": r["t_event"].isoformat()}


def at(x: dict) -> tuple[str, int | None, str]:
    """网关 found 里的一项是哪一样东西（found_in 的键）。"""
    return x["kind"], x["seq"], x["t"]


def found_in(conn: Connection, found: list[dict]) -> dict[tuple, set[Source]]:
    """查到的资料（网关的 found）各出自哪里：
      · 他对秘书说的话：那一轮。提醒、秘书说的话：它的 seen，没写的说不清。照编号取最后一版（_latest）：检索慢一步，查到的那一行还是旧的，给出去的提醒已经是新的字
      · 办的事那一篇：那件事，和里面引着的记住的事（_quoted）；执行模型查得了整本总账以后办的，说不清。备忘和它的转写：那条备忘
      · 每小时、每天的总结：那一段时间里录的备忘。那一段里录到了秘书自己的窗口、本机 Qwen Code 的终端的，说不清。两样都照总账数（_heard_in）
      · 秘书自己的窗口、本机 Qwen Code 的终端（_his_words）：说不清，上面有他说过的话，认不出是哪一句
      · 别的（邮件、网页、日历、别的 App）没有出处：里面有没有他的私事，发以前照样认"""
    rows = {r["seq"]: r for r in conn.execute("SELECT seq, source_id, kind, ext_id, payload FROM records WHERE seq = ANY(%s) AND erased_by IS NULL",
                                              ([x["seq"] for x in found if x["seq"] is not None],))}
    said = {k: _latest(conn, k, [r["ext_id"] for r in rows.values() if r["source_id"] == SOURCE and r["kind"] == k]) for k in (REMINDER, PROACTIVE)}

    def one(x: dict) -> set[Source]:
        if x["kind"] in erase.SUMMARY_SPAN:
            return _heard_in(conn, x)
        r = rows.get(x["seq"])
        if r is None:
            return {LOST}
        p = r["payload"]
        if r["source_id"] in (SOURCE, GW_SOURCE):
            return {(p["conversation_id"], p["turn"])} if r["kind"] == MESSAGE else said[r["kind"]][r["ext_id"]] if r["kind"] in said else {UNCLEAR}
        if r["source_id"] == errand.SOURCE:
            return {Errand(errand.id_of(r["ext_id"])), *_quoted(conn, errand.id_of(r["ext_id"]))}
        if r["kind"] == VOICE_MEMO:
            return {Memo(r["source_id"], r["ext_id"])}
        return {UNCLEAR} if _his_words(p.get("app"), p.get("window")) else set()
    return {at(x): one(x) for x in found}


def _his_words(app: str | None, window: str | None) -> bool:
    """这个窗口上有没有他对秘书说的话：秘书自己的窗口（own_window）；本机的 Qwen Code（./ask 开的，标题「Qwen - 文件夹名」，终端常在前面加上自己的
    文件夹名）：他在里面说的，总账里没有原话，所以屏幕上那一份照样搬、照样查得到。"""
    return own_window(app, window) or "Qwen" in title_parts(window)


def _quoted(conn: Connection, id: str) -> set[Source]:
    """办的一件事（id）那一篇里引着的记住的事，它们自己和各自的出处。每一格的依据写着编号和那一句：那一句找不到了，是彻底删了（LOST）。
    执行模型、判办完没有的模型自己写的字（_wrote）里没写引着哪一条：这件事开头到那时候记着过的，照字认（mentioned）：它读的时候还没改、还没去掉。
    执行模型后来能查整本总账、读文件、跑命令了（它那时记的每一步带着 kind，每一轮末尾另有 errand.reply），查了什么没记下来：写的字说不清出自哪里。
    他的一句带着它停下来问的话（asked），也算：那一轮的 errand.reply 可能还没记、记到一半断了。
    没有步骤、只有问 Gemini 的和判定的（一步没做，或者步骤彻底删了），看不出是哪时候办的，也算说不清。
    出生日期常分成年、月、日三格填，电话也有分两格的：一格和它前面填的两格连起来再看一次。"""
    kinds = [errand.SAID, errand.STEP, errand.CONSULT, errand.VERDICT]
    rows = conn.execute("SELECT seq, kind, payload FROM records WHERE source_id = %s AND kind = ANY(%s) AND split_part(ext_id, '/', 1) = %s AND erased_by IS NULL"
                        " ORDER BY seq", (errand.SOURCE, kinds, id)).fetchall()
    lines = [ledger.memory_entry(r) for r in conn.execute(
        "SELECT seq, kind, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = ANY(%s) AND device_id = %s AND erased_by IS NULL ORDER BY seq",
        (SOURCE, [FACT, HABIT], SERVER))]
    out, start, cells = set(), min((r["seq"] for r in rows), default=0), []
    first = {e["id"]: e["seq"] for e in lines if e["seq"] < start}              # 每一条在开头是哪一版：再早的它没读过
    for r in rows:
        before = [e for e in lines if e["seq"] < r["seq"]]
        cited = {(e["id"], e["line"]): e for e in before}
        cites, wrote = {(c["id"], c["line"]) for c in r["payload"].get("cites") or [] if "id" in c}, _wrote(r["kind"], r["payload"])
        if r["kind"] == errand.STEP and r["payload"].get("value"):
            cells.append(r["payload"]["value"])
            wrote += "\n" + ",".join(cells[-3:])
        used = [cited[k] for k in cites & cited.keys()] + [e for e in before if e["seq"] >= first.get(e["id"], 0) and e["status"] == "active" and mentioned(wrote, e["line"])]
        out |= recalled(used, r["seq"]) | ({LOST} if cites - cited.keys() else set())
    free = conn.execute("SELECT bool_or(kind = %s OR kind = %s AND payload ? 'kind' OR kind = %s AND payload ? 'asked') OR bool_or(kind = ANY(%s)) AND NOT bool_or(kind = %s) AS yes FROM records"
                        " WHERE source_id = %s AND split_part(ext_id, '/', 1) = %s AND erased_by IS NULL",
                        (errand.REPLY, errand.STEP, errand.SAID, [errand.CONSULT, errand.VERDICT], errand.STEP, errand.SOURCE, id)).fetchone()
    return out | ({UNCLEAR} if free["yes"] else set())


def _wrote(kind: str, p: dict) -> str:
    """办的事的一条记录里，模型自己写的、会写进那一篇的字（projections/errand.py）：停下来问他的话；填的是什么、怎么推的、猜的理由和说是网页上的那一句；
    要打开的网址里带着的字（搜的是什么）；问 Gemini 的话；判办完没有的理由。它读过关于他的事。他自己说的、网页的标题、点过的网址不在里面。"""
    if kind == errand.VERDICT:
        return "\n".join(x["reason"] or "" for x in p["requirements"])
    keys = {errand.SAID: ("asked",), errand.CONSULT: ("question",), errand.STEP: ("value", "typed", "how", *(() if p.get("basis") == "said" else ("source",)))}[kind]
    to = urlsplit(p["url"]) if p.get("do") == "open" else None
    return "\n".join([*(p[k] for k in keys if p.get(k)), *([unquote_plus(f"{to.path} {to.query} {to.fragment}")] if to else [])])


def drawn(conn: Connection, items: list[dict], since: int) -> set[Source]:
    """给模型看过的几样资料（found 的样子）：它们自己，和它们各自的出处。since：读它们以前总账写到哪一行。
    它们的出处（seen）在写下的时候已经并齐了，不用再往上找。"""
    return {*(Used(*at(x), since) for x in items), *(s for x in found_in(conn, items).values() for s in x)}


def recalled(entries: list[dict], since: int) -> set[Source]:
    """给模型看过的、字里引着的几条记住的事：它们自己，和它们各自的出处。since 同上。"""
    return {*(Used(e["kind"], e["seq"], str(e["changed_ms"]), since) for e in entries), *(s for e in entries for s in told_in(e))}


def _ways(conn: Connection, things: list[dict], since: int) -> list[set[Source]]:
    """几样东西各自的 drawn、recalled。things：记住的事（memory 的 entry，有 line），或者总账里的行（提醒、秘书说过的话，字在 text）。"""
    of = found_in(conn, [ref(x) for x in things if "line" not in x])
    return [recalled([x], since) if "line" in x else {Used(*at(ref(x)), since)} | of[at(ref(x))] for x in things]


def given(conn: Connection, things: list[dict], since: int) -> set[Source]:
    """给模型看过的几样东西（things 同上）：写出来的就出自它们，和它们各自的出处。"""
    return set().union(*_ways(conn, things, since))


def span(conn: Connection, x: dict) -> tuple[datetime, datetime]:
    """found 里的一小时、一天的总结，说的是哪一段时间。"""
    level, usual = erase.SUMMARY_SPAN[x["kind"]]
    start = datetime.fromisoformat(x["t"])
    return start, conn.execute("SELECT max(t_end) AS t FROM screen_summaries WHERE level = %s AND t_start = %s", (level, start)).fetchone()["t"] or start + usual


def _heard_in(conn: Connection, x: dict) -> set[Source]:
    """一小时、一天的总结出自哪里：那一段时间里录的备忘。发的时候照时间查。备忘、屏幕帧都照总账数：转写表、片段表是投影，换了模型、改了切法就清空重算，
    那时候总结还在。"""
    start, end = span(conn, x)
    mine = any(_his_words(r["app"], r["w"]) for r in conn.execute(
        "SELECT DISTINCT payload->>'app' AS app, payload->>'window' AS w FROM records WHERE kind = %s AND erased_by IS NULL AND t_event >= %s AND t_event < %s", (FRAME, start, end)))
    return _memos(conn, start, end) | ({UNCLEAR} if mine else set())


def _memos(conn: Connection, start: datetime | None = None, end: datetime | None = None) -> set[Memo]:
    """总账里带录音的备忘（没删的），start 起、end 以前开始录的。还没转完的也在内；转完了没有字的，算他什么都没说（_judged）。"""
    return {Memo(r["source_id"], r["ext_id"]) for r in conn.execute(
        "SELECT DISTINCT r.source_id, r.ext_id FROM records r JOIN record_blobs b ON b.record_seq = r.seq AND b.role = 'original' WHERE r.kind = %s"
        " AND r.erased_by IS NULL AND r.t_event >= coalesce(%s, '-infinity'::timestamptz) AND r.t_event < coalesce(%s, 'infinity'::timestamptz)", (VOICE_MEMO, start, end))}


def behind(rows: list[dict], p: dict, *keys: str) -> list[dict]:
    """写一轮（p）的时候给模型看过的前几轮，它们写的时候又看过的，一层层并进来。keys：shown 是写要发的那一份时看的，history 是本机的几步看的；
    不给是两样都算。rows：这个对话的每一轮。彻底删了的不在里面。"""
    by, out, todo = {q["turn"]: q for q in rows}, {}, [p]
    while todo:
        q = todo.pop()
        for n in {n for k in keys or ("shown", "history") for n in q.get(k) or []} - out.keys():
            if n in by:
                out[n] = by[n]
                todo.append(by[n])
    return [out[n] for n in sorted(out)]


def origin(conn: Connection, rows: list[dict], p: dict, since: int | None = None) -> set[Source]:
    """一轮（p）要发的、发过的那一份出自哪里：它自己、写的时候给它看过的前几轮（shown，behind）说的话，和它们各自记着的出处（from）。
    给它看过的有一轮彻底删了、擦过字：LOST。rows：这个对话的每一轮。since：p 还没写进总账的，它开始的时候总账写到哪一行。"""
    chain, conv = [*behind(rows, p, "shown"), p], p["conversation"]
    ids = [f"{conv}/{q['turn']}" for q in chain]
    wrote = {r["ext_id"]: r["seq"] for r in conn.execute("SELECT ext_id, min(seq) AS seq FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s)"
                                                         " GROUP BY 1", (GW_SOURCE, TURN, ids))} | ({} if since is None else {ids[-1]: since})
    wiped = {r["x"]: r["seq"] for r in conn.execute(
        "SELECT x, max(r.seq) AS seq FROM records r, jsonb_array_elements_text(r.payload->'scrubbed') x WHERE r.source_id = %s AND r.kind = %s"
        " AND x = ANY(%s) GROUP BY 1", (erase.SOURCE, erase.ERASE, ids))}
    out: set[Source] = {(conv, q["turn"]) for q in chain}
    if {n for q in chain for n in q.get("shown") or []} - {q["turn"] for q in chain} or any(wiped.get(i, 0) > wrote[i] for i in ids):
        out.add(LOST)
    return out.union(*(unpack(q.get("from")) for q in chain))


def answered(conn: Connection, rows: list[dict], p: dict) -> set[Source]:
    """来源包括每一条实际提供给回答模型的记忆。历史旧版的全量 read 也按暴露处理。
    没有来源、记录被删除或前轮不齐，仍按不确定或丢失保护。"""
    chain = [*behind(rows, p), p]
    here = [q for q in chain if q.get("answered_by") == "local" or "local_answer" in q]          # 云端答的，后面只给看他问的
    read = {i: list((q.get("memory") or {}).get("read", {}).values()) for i, q in enumerate(here)}
    lines = {r["seq"]: ledger.memory_entry(r) for r in conn.execute("SELECT seq, kind, ext_id, t_event, payload FROM records WHERE seq = ANY(%s) AND erased_by IS NULL",
                                                                    ([n for ns in read.values() for n in ns],))}
    out: set[Source] = {(q["conversation"], q["turn"]) for q in chain}
    if any("history" not in q for q in here):
        out.add(UNCLEAR)
    if {n for q in here for k in ("shown", "history") for n in q.get(k) or []} - {q["turn"] for q in chain}:
        out.add(LOST)
    for seqs in read.values():
        for seq in seqs:
            out.update(recalled([lines[seq]], seq) if seq in lines else {LOST})
    return out.union(*found_in(conn, [x for q in here for x in q.get("found") or []]).values(), *(unpack(q.get("note_from")) for q in here))


def rounds(conn: Connection, which: set[Round], here: Round | None = None, clicked: tuple[str, int] | None = None) -> dict[Round, list[str] | None]:
    """以前的几轮里他说的话，各带着哪几类私事：那一轮认出的；没配云端的时候说的没有认，是空的，发以前照样认。不能发的是 None：
      · 他在那一轮里说了别往外发的（stay），没认过他说没说的（heeded：出错了、按了停），没走到认私事那一步的，彻底删了的
      · 后来有一轮说了别往外发，它是那一轮的本机模型看得到的（HISTORY）：他指的是前面哪一轮不去猜。后来的一轮还没认过说没说的，当他说了
    here：正在办的那一轮，不算后来的。clicked：他在哪个对话里点了“这次发”、那一下在总账里的编号：那以前后来的几轮说的，这个对话里不再算（点的在后）。"""
    from ..contracts import HISTORY
    turns: dict[str, dict[int, dict]] = {c: {} for c, _ in which}
    for r in conn.execute(
            "SELECT DISTINCT ON (ext_id) ext_id, min(seq) OVER (PARTITION BY ext_id) AS seq, payload->>'status' AS status, payload->>'stay' AS stay,"
            " payload->'heeded' IS NOT NULL AS heeded, payload->'no_cloud' IS NOT NULL AS no_cloud, payload->'sensitive'->'found' AS found FROM records"
            " WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL AND split_part(ext_id, '/', 1) = ANY(%s)"
            " ORDER BY ext_id, t_captured DESC, seq DESC", (GW_SOURCE, TURN, GATEWAY, list(turns))):
        c, n = r["ext_id"].rsplit("/", 1)
        turns[c][int(n)] = r
    for r in conn.execute("SELECT payload->>'conversation_id' AS c, (payload->>'turn')::int AS n, min(seq) AS seq FROM records WHERE source_id = %s"
                          " AND kind = %s AND erased_by IS NULL AND payload->>'conversation_id' = ANY(%s) AND payload->>'turn' IS NOT NULL GROUP BY 1, 2",
                          (SOURCE, MESSAGE, list(turns))):           # 他刚说的，那一轮还没写进总账
        turns[r["c"]].setdefault(r["n"], {"seq": r["seq"], "status": None, "stay": None, "heeded": False})

    def covers(c: str, m: int, n: int) -> bool:
        """第 m 轮说了（或者没认过说没说）别往外发，第 n 轮算不算在里面。"""
        x = turns[c][m]
        if m <= n or (c, m) == here or x["heeded"] and x["stay"] != "now" or clicked and c == clicked[0] and x["seq"] < clicked[1]:
            return False
        done = [k for k in sorted(turns[c]) if k < m and turns[c][k]["status"] == "done"][-HISTORY:]
        return len(done) < HISTORY or n >= done[0]

    def has(c: str, n: int) -> list[str] | None:
        x = turns[c].get(n)
        if x is None or x["stay"] or not x["heeded"] or any(covers(c, m, n) for m in turns[c]):
            return None
        return [] if x["no_cloud"] else x["found"]
    return {(c, n): has(c, n) for c, n in which}


# 办的事里他说的每一句（ids：哪几件事，空是每一件）：最后那一版的 seq，和它以后认的结果（stay，没认过的是空）
_SAID = ("(SELECT ext_id, max(seq) AS seq FROM records WHERE source_id = %(errand)s AND kind = %(said)s AND erased_by IS NULL"
         " AND (%(ids)s::text[] IS NULL OR split_part(ext_id, '/', 1) = ANY(%(ids)s)) GROUP BY 1) s"
         " LEFT JOIN LATERAL (SELECT payload->'stay' AS stay FROM records a WHERE a.source_id = %(source)s AND a.kind = %(audit)s AND a.device_id = %(server)s"
         " AND a.ext_id = s.ext_id AND a.seq > s.seq AND a.erased_by IS NULL ORDER BY a.seq DESC LIMIT 1) a ON true")
_DID = {"errand": errand.SOURCE, "said": errand.SAID, "source": SOURCE, "audit": AUDIT_REMEMBER, "server": SERVER}


def _judged(conn: Connection, which: set[Told]) -> dict[Told, bool | None]:
    """办的几件事、几条备忘、在别处打的几句、清单上的几行里他说没说别往外发：有一句说了是 True，每一句都认过、都没说是 False，别的（有没认过的）是 None。认的结果在各自的
    留底里（stay）：办的事每一句一条（audit.remember），备忘每一份录音一条（audit.memo；手机补送过一版、录音没换的，不另认；转完了没有字的，不用认），打的一句、清单上的一行一条
    （audit.typed）。清单上的一行，后来改了字的那几行（它们的 was、看它们的留底 audit.check 的 was 里有它）也算：改成写着别往外说的，是说了，改了还没认的，是没认过。
    留底里没有这一项的、还没有留底的，是没认过。"""
    ids, memos = [x.id for x in which if isinstance(x, Errand)], [x for x in which if isinstance(x, Memo)]
    out: dict[Told, bool | None] = dict.fromkeys(which)
    if listed := [x for x in which if isinstance(x, Typed) and x.kind == CHECKLIST]:
        known, later = _counted(conn), defaultdict(set)
        for r in [*known.values(), *conn.execute("SELECT DISTINCT payload->>'item_id' AS id, payload->'was' AS was FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
                                                 " AND erased_by IS NULL AND jsonb_array_length(payload->'was') > 0", (SOURCE, AUDIT_CHECK, SERVER))]:
            for i in r["was"]:
                later[i].add(r["id"])
        for x in listed:
            stays = {known[i]["stay"] for i in {x.id} | later[x.id] if i in known}
            out[x] = True if True in stays else False if x.id in known and None not in stays else None
    out |= {Errand(r["id"]): True if r["said"] else False if r["every"] else None for r in conn.execute(
        "SELECT split_part(s.ext_id, '/', 1) AS id, bool_or(coalesce(a.stay = 'true', false)) AS said, bool_and(coalesce(a.stay = 'false', false)) AS every"
        f" FROM {_SAID} GROUP BY 1", {**_DID, "ids": ids})}
    out |= {Typed(r["kind"], r["ext_id"]): r["stay"] for r in conn.execute(
        f"SELECT kind, ext_id, {_STAY} AS stay FROM {_TYPED} WHERE kind || '/' || ext_id = ANY(%(which)s)", {**_IN, "which": [f"{x.kind}/{x.id}" for x in which if isinstance(x, Typed)]})}
    if memos:
        audios: dict[Memo, list[dict]] = {}
        for r in conn.execute(
                "SELECT DISTINCT r.source_id, r.ext_id, b.sha256, EXISTS (SELECT 1 FROM voice_transcripts v WHERE v.source_id = r.source_id AND v.ext_id = r.ext_id"
                " AND v.audio_sha256 = b.sha256 AND v.text = '') AS silent FROM unnest(%s::text[], %s::text[]) x(source_id, ext_id) JOIN records r USING (source_id, ext_id)"
                " JOIN record_blobs b ON b.record_seq = r.seq AND b.role = 'original' WHERE r.kind = %s AND r.erased_by IS NULL",
                ([x.source for x in memos], [x.ext_id for x in memos], VOICE_MEMO)):
            audios.setdefault(Memo(r["source_id"], r["ext_id"]), []).append(r)
        said: dict[str, dict] = {}              # 「来源|备忘编号」→ 哪份录音 → 说没说
        for r in conn.execute("SELECT * FROM (SELECT seq, regexp_replace(ext_id, '[|][0-9]+$', '') AS memo, payload->>'audio' AS audio, payload->'stay' AS stay FROM records"
                              " WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL) a WHERE memo = ANY(%s) ORDER BY seq",
                              (SOURCE, AUDIT_MEMO, SERVER, [f"{x.source}|{x.ext_id}" for x in memos])):
            said.setdefault(r["memo"], {})[r["audio"]] = r["stay"]
        for x in memos:
            mine, heard = audios.get(x), said.get(f"{x.source}|{x.ext_id}", {})
            out[x] = True if True in heard.values() else False if mine and all(a["silent"] or heard.get(a["sha256"]) is False for a in mine) else None
    return out


def _quiet(conn: Connection, which: set[Told]) -> set[Told]:
    """办的哪几件事、哪几条备忘、清单上的哪几行、在别处打的哪几句，他说的都认过、没有一句说了别往外发。"""
    return {x for x, said in _judged(conn, which).items() if said is False}


def classified(rows: list[dict], *, disclosure=True) -> dict[int, bool | None]:
    """Only positive confidentiality evidence crosses IDs. An unreviewed row
    cannot acquire clearance from a different ID. Ignore erased versions even
    when a later review still names their sequence number."""
    from .memory import privacy_key

    heard = {int(n) for r in rows for n, yes in (r["heard"] or {}).items() if yes is True}
    clear = {int(n) for r in rows for n, yes in (r["heard"] or {}).items() if yes is False}
    # Older false flags depended on an additional, now removed free-text filter.
    # Without proof of a structured review, keep that version and its copies local.
    legacy = {int(n) for r in rows if disclosure and not r.get("privacy_version") for n, yes in (r["heard"] or {}).items() if yes is False}
    restricted, checked = set(), set()
    for r in rows:
        if (r["hush"] is True or r["seq"] in heard or r["seq"] in legacy
                or disclosure and r["hush"] is False and not r.get("privacy_version")):
            restricted.add(privacy_key(r["line"]))
        if r["hush"] is False or r["seq"] in clear:
            checked.add((r["ext_id"], r["line"]))
    return {r["seq"]: True if privacy_key(r["line"]) in restricted else
            False if (r["ext_id"], r["line"]) in checked else None for r in rows}


def written(conn: Connection, ids: list[str] | None = None) -> dict[tuple[str, str], list[tuple[int, str, bool | None]]]:
    """Read retained versions before filtering by ID. A move or an ordinary removal cannot declassify a line."""
    if ids == []:
        return {}
    rows = conn.execute("SELECT seq, kind, ext_id, payload->>'line' AS line, payload->'hush' AS hush, payload->'heard' AS heard,"
                        " payload->>'privacy_version' AS privacy_version FROM records WHERE source_id = %s"
                        " AND kind = ANY(%s) AND device_id = %s AND erased_by IS NULL ORDER BY seq",
                        (SOURCE, [FACT, HABIT], SERVER)).fetchall()
    state = classified(rows)
    wanted = None if ids is None else set(ids)
    out: dict[tuple[str, str], list] = {}
    for r in rows:
        if wanted is None or r["ext_id"] in wanted:
            out.setdefault((r["kind"], r["ext_id"]), []).append((r["seq"], r["line"], state[r["seq"]]))
    return out


def _own(conn: Connection, used: set[Used]) -> dict[Used, bool | None]:
    """用过的资料里记住的那几条，他自己写没写着别往外说。看用的那一版和它以后的每一版：有一版写着是 True（那时候写着、后来去掉了那几个字的也是；
    那时候没写、后来补上的也是），每一版都认过、都没写是 False，别的（有一版没认过的）是 None。用的时候已经改掉了的，不算。"""
    mine = [x for x in used if x.kind in (FACT, HABIT)]
    ids = {r["seq"]: r["ext_id"] for r in conn.execute("SELECT seq, ext_id FROM records WHERE seq = ANY(%s)", ([x.seq for x in mine],))}
    lines, out = written(conn, list(set(ids.values()))), {}
    for x in mine:
        said = [s for seq, _, s in lines.get((x.kind, ids[x.seq]), []) if seq >= x.seq]
        out[x] = True if True in said else False if said and None not in said else None
    return out


def _erased(conn: Connection, used: set[Used]) -> set[Used]:
    """用过的资料里，用过以后彻底删了的那几样。"""
    out = set()
    for since in {x.since for x in used}:
        mine = [x for x in used if x.since == since]
        if erase.touches_erased(conn, [asdict(x) for x in mine], since):
            out |= {x for x in mine if erase.touches_erased(conn, [asdict(x)], since)}
    return out


def gone(conn: Connection, sources: set[Source]) -> bool:
    """出处里有没有彻底删了的。"""
    return LOST in sources or bool(_erased(conn, {x for x in sources if isinstance(x, Used)}))


def carried(conn: Connection, things: dict, here: Round | None = None, clicked: tuple[str, int] | None = None) -> dict:
    """几样东西（things：哪一样 → 它的出处）各带着哪几类：哪一样 → 类；出处里有一处不能发的、说不清的、彻底删了的是 None。
    here：现在这一轮，不算以前的；clicked 见 rounds。"""
    every = {s for x in things.values() for s in x} - {here}
    of = rounds(conn, {s for s in every if isinstance(s, tuple)}, here, clicked)
    told, used = {s for s in every if isinstance(s, Told)}, {s for s in every if isinstance(s, Used)}
    bad = every & {UNCLEAR, LOST} | told - _quiet(conn, told) | {x for x, said in _own(conn, used).items() if said is not False} | _erased(conn, used)

    def total(x: set[Source]) -> list[str] | None:
        got = [of[s] for s in x - {here} if isinstance(s, tuple)]
        return None if x & bad or None in got else [k for k in TOPICS if any(k in g for g in got)]
    return {k: total(x) for k, x in things.items()}


QUIET = "有一件事要跟你说"


def banner(conn: Connection, message_id: str, body: str) -> str:
    """推送的横幅、锁屏上写的那一句（push.py，每次送以前问）：别人看得到。秘书主动说的一句（message_id）、一轮的回答（「对话/第几轮」；云端答的照发出去的
    那一份算，origin；本机答的照 answered），出处里有一处不能发的（carried 是 None）：他说过别往外说的、没认过的、说不清的、删了的，只写 QUIET，
    点开才看得到全文。照这一刻算：说完、还没送到的时候他才说的，也算。不在总账里的只有测试推送那一句（server.listen），照原样。"""
    from ..gateway import turns
    conv, _, turn = message_id.partition("/")
    if turn:
        rows = turns(conn, conv)
        p = next((p for p in rows if p["turn"] == int(turn)), None)
        seen = {UNCLEAR} if p is None else origin(conn, rows, p) if p.get("answered_by") == "cloud" else answered(conn, rows, p)
    else:
        h = ledger.head(conn, PROACTIVE, message_id)
        seen = unpack(h["payload"].get("seen")) if h else set()
    return QUIET if carried(conn, {0: seen})[0] is None else body


def shut(topics: list[str] | None, grants: dict[str, dict]) -> bool:
    """带着这几类的一样东西（carried）此刻不能照常发：不能发的那几处的，或者有一类没开着。"""
    return topics is None or any(grants[k]["send"] is not True for k in topics)


def preloadable(turn: dict, grants: dict[str, dict]) -> bool:
    """Keep already classified, currently closed topics out of automatic history.
    This is only a candidate filter. It cannot authorize disclosure or remove a source.
    A later manual read, including a local quotation, still carries the original turn.
    """
    topics = {k for field, key in (("sensitive", "found"), ("outgoing", "topics"), ("held", "topics"))
              for k in (turn.get(field) or {}).get(key, ())}
    return not shut(list(topics), grants)


def held(conn: Connection, ways: dict, here: Round | None = None) -> set:
    """几样东西（ways：哪一样 → 它的出处）里，此刻不能照常发的那几样。here 见 rounds。"""
    grants = sendable(conn, [])
    return {k for k, topics in carried(conn, ways, here).items() if shut(topics, grants)}


# 「别告诉别人」「别发给云端」这几个字本身：哪句话里都会有（「告诉我明天的天气」），一样不算提到了同一件事
_SAYING = re.compile("告诉|别人|外人|旁人|往外|外[说传发面]|云端|保密|发[给到出]|[说传]出去|本机")


def mentioned(text: str, line: str) -> bool:
    """text 里提没提到记着的一句、说过的一句（line）：有两个字连着一样、一个一样的英文词（plain.mentions，宁可多认），或者一样的一个号码、同一天。"""
    return mentions(text, _SAYING.sub(" ", line)) or bool(_figures(text) & _figures(line) or _days(text) & _days(line))


def _figures(text: str) -> set[str]:
    """一句里三位以上的数，怎么分组写都一样；长的只看末八位（前面可能带着国家的号）。光是一个年份的不算。"""
    return {x[-8:] for x in re.findall(r"\d{3,}", re.sub(r"(?<=\d)[,-](?=\d)", "", phrase.flat(text))) if not re.fullmatch(r"(?:19|20)\d\d", x)}


# 一句里的日子（_days）：数、英文的月名，中间只隔着空格、标点、年月日这几个字；中文写的数先换成阿拉伯数字
_PART = re.compile("[0-9]+|(?<![a-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])")
_BETWEEN = re.compile(r"(?:st|nd|rd|th)?[\s,./'’年月日号–-]{0,5}(?:of\s{1,3})?")
_HAN = re.compile(r"[〇零一二三四五六七八九十]{1,4}(?=\s?[年月日号])|(?<=月)[一二三四五六七八九十]{1,3}")
_YEAR = "(?:19|20)[0-9]{2}"


def _days(text: str) -> set[tuple[int, int]]:
    """一句里写着哪几天：（月，日）。年、月、日哪个在前、怎么隔开、连成一串都认；「12/03」分不清哪个是月，两种都算。年份不比：没写年的也算同一天。
    光是一个年份、一年里的一个月，不是一天。"""
    def arabic(m: re.Match) -> str:
        return str(phrase.number(m[0]) or m[0].translate(str.maketrans("〇零一二三四五六七八九", "00123456789")))        # 「一九八七」不是一个数，一个字一个字换
    t = _HAN.sub(arabic, unicodedata.normalize("NFKC", text).lower())
    parts, got = [*_PART.finditer(t)], []

    def between(i: int) -> str | None:
        """第 i 个和下一个中间隔着的字；没有下一个，或者隔着别的字，None。"""
        gap = t[parts[i].end():parts[i + 1].start()] if 0 <= i < len(parts) - 1 else None
        return gap if gap is not None and _BETWEEN.fullmatch(gap) else None

    def year(i: int) -> bool:
        return bool(re.fullmatch(_YEAR, parts[i][0]))
    for i, x in enumerate(m[0] for m in parts):
        if len(x) == 6 and x.isdigit():                       # 870312、120387
            got += [(x[2:4], x[4:]), (x[:2], x[2:4]), (x[2:4], x[:2])]
        if len(x) == 8 and re.match(_YEAR, x[4:]):            # 12031987
            got += [(x[:2], x[2:4]), (x[2:4], x[:2])]
        got += re.findall(f"(?={_YEAR}([0-9]{{2}})([0-9]{{2}}))", x)          # 19870312，身份证号里的也是
        if (gap := between(i)) is None:
            continue
        y = parts[i + 1][0]
        if x.isalpha() or y.isalpha():
            got.append((x, y) if x.isalpha() else (y, x))
        elif "月" in gap or between(i - 1) is not None and year(i - 1):
            got.append((x, y))
        elif re.search("[/.–-]", gap) or between(i + 1) is not None and year(i + 2):
            got += [(x, y), (y, x)]
    at = [("janfebmaraprmayjunjulaugsepoctnovdec".index(m[:3]) // 3 + 1 if m.isalpha() else int(m) if len(m) < 3 else 0, int(d) if d.isdigit() and len(d) < 3 else 0)
          for m, d in got]
    return {(m, d) for m, d in at if 0 < m < 13 and 0 < d < 32}


def offer(conn: Connection, things: list[dict], since: int, here: Round | None = None) -> list[dict]:
    """默认候选只看可传递的来源。授权本机显式读取另走目录，读过就记来源。"""
    no = held(conn, dict(enumerate(_ways(conn, things, since))), here)
    return [x for i, x in enumerate(things) if i not in no]


def closed(conn: Connection, things: list[dict], since: int, here: Round | None = None) -> list[dict]:
    """things（同 _ways）里此刻不能照常发的几条。"""
    no = held(conn, dict(enumerate(_ways(conn, things, since))), here)
    return [x for i, x in enumerate(things) if i in no]


def told(conn: Connection) -> set[Told]:
    """总账里对话以外他说过话的每一处（没删的）：办的每件事，每条带录音的备忘，清单上读到过的每一行（还没认就去掉了的不算），在别处打的每一句。"""
    return (_memos(conn) | {Typed(r["kind"], r["ext_id"]) for r in conn.execute(f"SELECT kind, ext_id FROM {_TYPED}", _IN)}
            | {Errand(r["id"]) for r in conn.execute("SELECT DISTINCT split_part(ext_id, '/', 1) AS id FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL",
                                                     (errand.SOURCE, errand.SAID))}
            | {Typed(CHECKLIST, i) for i in _counted(conn)})


@dataclass(frozen=True)
class Secret:
    """他说过的一句，说了别往外发，或者还没认过说没说（secrets）。"""
    kind: str                       # 总账里的哪一种、哪一条
    id: str
    line: str | None                # 他的原话。备忘还没转成字，是 None
    around: tuple[str, ...] = ()    # 同一次谈话、同一件事里他另外说的：「刚才说的别告诉别人」自己没说是什么事
    lost: bool = False              # 没有字，也不会再有了：手机上删了的备忘；没转成字、也没认过的


def secrets(conn: Connection, here: Round | None = None, clicked: tuple[str, int] | None = None) -> list[Secret]:
    """他说过别往外说的每一句，在哪儿说的（没删的）；还没认过说没说的也在里面。名单只有这一份，问 Gemini 以前弹不弹框（ever）、别往外说的一查（kept.py）都用它。
      对话      说了的那一轮，带着它盖住的前几轮（同 rounds）和它后面几轮。刚说的、还没写成一轮的也算。here：正在办的那一轮，不算
      对话以外  told 的每一处，_LINES 说各是哪几句
      记住的事  每一版：改掉了、去掉了的，照着它写的还在
    clicked：同 rounds，他点“这次发”以前在那个对话里说的不算。"""
    stays = {x: stay for x, stay in _judged(conn, told(conn)).items() if stay is not False}
    return [*_spoken(conn, here, clicked), *(x for kind in get_args(Told) for x in _LINES[kind](conn, {x: stay for x, stay in stays.items() if isinstance(x, kind)})),
            *(Secret(kind, id, line) for (kind, id), lines in written(conn).items() for _, line, stay in lines if stay is not False)]


def _spoken(conn: Connection, here: Round | None, clicked: tuple[str, int] | None) -> list[Secret]:
    from ..contracts import HISTORY
    out: list[Secret] = []
    talks: dict[str, dict[int, dict]] = {}
    for r in conn.execute(
            "SELECT v.ext_id, v.first AS seq, p.status = 'done' AS done, p.question AS line, CASE WHEN p.stay = 'now' THEN true WHEN p.heeded IS NOT NULL THEN false END AS stay"
            " FROM (SELECT DISTINCT ON (ext_id) ext_id, seq, min(seq) OVER (PARTITION BY ext_id) AS first FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
            " AND erased_by IS NULL ORDER BY ext_id, t_captured DESC, records.seq DESC) v JOIN records r USING (seq),"           # 先挑出最后一版，再拆它：一轮的全文很长，每一版都拆要好几秒
            " jsonb_to_record(r.payload) AS p(status text, question text, stay text, heeded jsonb)", (GW_SOURCE, TURN, GATEWAY)):
        c, n = r["ext_id"].rsplit("/", 1)
        talks.setdefault(c, {})[int(n)] = r
    for r in conn.execute("SELECT payload->>'conversation_id' AS c, (payload->>'turn')::int AS n, seq, payload->>'text' AS line FROM records WHERE source_id = %s"
                          " AND kind = %s AND erased_by IS NULL AND payload->>'turn' IS NOT NULL ORDER BY seq", (SOURCE, MESSAGE)):
        talks.setdefault(r["c"], {}).setdefault(r["n"], {"seq": r["seq"], "done": False, "line": r["line"], "stay": None})
    for c, rows in talks.items():
        for n, r in rows.items():
            if r["stay"] is False or (c, n) == here or clicked and c == clicked[0] and r["seq"] < clicked[1]:
                continue
            done = [k for k in sorted(rows) if k < n and rows[k]["done"]][-HISTORY:]
            near = [k for k in sorted(rows) if k < n and (len(done) < HISTORY or k >= done[0])] + [k for k in sorted(rows) if k > n][:HISTORY]
            out.append(Secret(TURN, f"{c}/{n}", r["line"], tuple(rows[k]["line"] for k in near)))
    return out


def _errand_lines(conn: Connection, stays: dict[Errand, bool | None]) -> list[Secret]:
    """办的事：说了的那一句，带着那件事里他另外说的、当时问他的。"""
    said: dict[str, list[dict]] = {}
    for r in conn.execute(f"SELECT s.ext_id, a.stay, r.payload->>'said' AS line, r.payload->>'asked' AS asked FROM {_SAID} JOIN records r ON r.seq = s.seq ORDER BY s.seq",
                          {**_DID, "ids": [x.id for x in stays]}):
        said.setdefault(errand.id_of(r["ext_id"]), []).append(r)
    return [Secret(errand.SAID, r["ext_id"], r["line"], tuple(x for q in rows for x in (q["asked"], q["line"] if q is not r else None) if x))
            for rows in said.values() for r in rows if r["stay"] is not False]


def _memo_lines(conn: Connection, stays: dict[Memo, bool | None]) -> list[Secret]:
    """备忘：整条，听着像词典里名字的地方注上那个名字。"""
    out = []
    for r in conn.execute("SELECT DISTINCT ON (r.source_id, r.ext_id) r.source_id, r.ext_id, r.gone, v.text, v.names, v.error FROM records r LEFT JOIN voice_transcripts v"
                          " ON v.record_seq = r.seq WHERE r.kind = %s AND r.erased_by IS NULL AND r.ext_id = ANY(%s) ORDER BY r.source_id, r.ext_id, r.t_captured DESC, r.seq DESC",
                          (VOICE_MEMO, [x.ext_id for x in stays])):
        if (x := Memo(r["source_id"], r["ext_id"])) in stays:
            out.append(Secret(VOICE_MEMO, x.ext_id, _spelled(r["text"], r["names"]) if r["text"] and not r["gone"] else None,
                              lost=r["gone"] or r["error"] is not None and stays[x] is not True))
    return out


def _typed_lines(conn: Connection, stays: dict[Typed, bool | None]) -> list[Secret]:
    """在别处打的一句；检查清单上的一行，字在它的留底里。"""
    said = [(r["kind"], r["ext_id"], r["text"]) for r in conn.execute(f"SELECT kind, ext_id, text FROM {_TYPED}", _IN)]
    return [Secret(kind, id, text) for kind, id, text in [*said, *((CHECKLIST, i, p["line"]) for i, p in _lines(conn).items())] if Typed(kind, id) in stays]


_LINES = {Errand: _errand_lines, Memo: _memo_lines, Typed: _typed_lines}          # Told 的每一种，他说的是哪几句


def _spelled(text: str, names: list[dict] | None) -> str:
    """备忘转出的字，听着像词典里名字的地方后面注上那个名字：要发的那一份里写的是词典里的写法。"""
    real = {n["heard"]: n["name"] for n in names or []}
    return re.sub("|".join(map(re.escape, sorted(real, key=len, reverse=True))), lambda m: f"{m[0]}（{real[m[0]]}）", text) if real else text


def ever(conn: Connection, but: str) -> str | None:
    """总账里他有没有说过别往外说的（secrets）。有一处还没认过的也算。有：在哪儿，一句。but：正在办的这件事（errand 的编号），它里面说没说由它自己当场认。"""
    return decisions.places(x.kind for x in secrets(conn) if x.kind != errand.SAID or errand.id_of(x.id) != but) or None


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
        why.append(f"{sensitive.names(sens['wait'])}开着，可{sens['wait_why']}")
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
        if p.get("no_cloud"):               # 没配云端：本来就只在本机答
            return None
        app.write([decisions.record(decisions.CLOUD, "这一轮只在本机答，没发给云端", decisions.SELF if p["stay"] in ("past", "kept", "why", "strategy") else decisions.SAID,
                                    sensitive.STAY[p["stay"]], by=decisions.CODE,
                                    conversation_id=conversation, turn=turn, refs=[{"kind": "gateway.turn", "id": f"{conversation}/{turn}"}], detail={"stay": p["stay"]}, t_ms=t)],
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
    app.say(conversation, "cloud", text, text[:60], since=since, seen=set(), message_id=mid, push=False,
            extra={"learn_id": lid, "decision_id": d["payload"]["decision_id"]}, also=[d, ledger.record(LEARN, lid, {
                "learn_id": lid, "conversation_id": conversation, "turn": turn, "topics": sens["ask"],
                "line": "、".join(TOPICS[k] for k in sens["ask"]), "correction_id": None,
                "decision_id": d["payload"]["decision_id"], "point": decisions.CLOUD, "action": None, "status": "asked",
                "message_id": mid, "habit_id": None, "answered": None, "created_ms": t}, t)])
    return lid


def _card(conn: Connection, q: dict, note: str, t: int) -> list[dict]:
    """卡片上的那句话改成：问的话，加上 note（上次怎么没发成）；摘要（通知上写的）跟着说没重答成。和现在一样的不写。"""
    r = ledger.head(conn, PROACTIVE, q["message_id"])
    text = QUESTION.format(topics=sensitive.names(q["topics"])) + note
    if r["payload"]["text"] == text:
        return []
    return [ledger.record(PROACTIVE, q["message_id"], {**r["payload"], "text": text, "summary": NOT_RESENT if note else text[:60],
                                                       "created_ms": r["payload"].get("created_ms") or ledger.ms(r["t_event"])}, t)]


class Changed(Exception):
    """他点的那张卡片问的是哪几类，和现在问的不一样。learn、message：现在的那一问、那条消息（App 看到的样子），一起换上，字和按钮说的才是同一件事。"""

    def __init__(self, learn: dict, message: dict):
        super().__init__(learn["id"])
        self.learn, self.message = learn, message


def current_click(conn: Connection, conversation: str, turn: int, claim: dict) -> bool:
    """The host must still have the exact signed choice for this turn, not just a sequence number."""
    rows = questions(conn, claim["learn_id"])
    if not rows or rows[0]["seq"] != claim["seq"]:
        return False
    q = rows[0]["payload"]
    if (q["status"] not in (ONCE, ALWAYS) or q["status"] != claim["by"] or q["topics"] != claim["topics"]
            or q["conversation_id"] != conversation or q["turn"] != turn):
        return False
    try:
        authority.device(conn, (q.get("answered") or {}).get("device_id"))
    except Conflict:
        return False
    return True


def answer(app, lid: str, how: str, seen: str, device_id: str) -> dict:
    """他点了卡片上的一样（how：once、always、never）。seen：他看到的那张卡片问的是哪几类（那时的 line）。还在问、问的不是这几类：Changed。
    同一样又来一次：这一轮有了云端的回答、正在重答，原样返回；没有的再发一次，算原来那一下的（那以后收回了就不发），什么都不多写。
    点过别的：Answered；彻底删了：memory.Gone。"""
    from . import memory
    from .learn import Answered
    max_bytes = app.s.max_batch_bytes
    with _opening(app.memory_files(), how == ALWAYS) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        authority.device(conn, device_id)
        rows = questions(conn, lid)
        if not rows:
            raise memory.Gone(lid)
        q, t = rows[0]["payload"], ledger.now_ms()
        conv, turn = q["conversation_id"], q["turn"]
        if q["status"] not in ("asked", how):
            raise Answered(lid)
        if q["status"] == "asked" and seen != q["line"]:
            raise Changed(ledger.learn_obj(rows[0]), ledger.message_obj(ledger.head(conn, PROACTIVE, q["message_id"])))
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

def reopen(app, conn: Connection, lid: str) -> bool:
    """点了发、没发成（调用方在事务里、拿着收件的锁）：卡片回到可以点的样子，写明上次没做成。因为里面还有没开着的
    别的类才没发的：卡片把那几类也写上一起问，他再点就是连它们一起点的。用到的东西彻底删了、再点也不会发的（gone）：只写明为什么。
    这一轮已经有云端的回答、卡片已经删了：不动。返回能不能再点。"""
    rows = questions(conn, lid)
    if not rows or rows[0]["payload"]["status"] not in (ONCE, ALWAYS):
        return False
    q = rows[0]["payload"]
    p, t = ledger.turn_head(conn, q["conversation_id"], q["turn"])["payload"], ledger.now_ms()
    if p["answered_by"] == "cloud":
        return False
    resent = p.get("resent") or {}
    if resent.get("state") == "gone":
        if card := _card(conn, q, f"\n没有重答：{resent['why']}。", t):
            ledger.append(conn, app.ctx.blobs, SERVER, card, app.s.max_batch_bytes)
        return False
    back = resent.get("back", [])
    q = {**q, "topics": [k for k in TOPICS if k in q["topics"] or k in back]}
    note = f"\n上次点了“{decisions.CLOUD_ANSWERS[q['status']]}”，没做成：{lost(p.get('resent'))}。这一轮现在是本机的回答，要发再点一次。"
    ledger.append(conn, app.ctx.blobs, SERVER, [*_card(conn, q, note, t), ledger.record(LEARN, lid, {
        **q, "status": "asked", "answered": None, "line": "、".join(TOPICS[k] for k in q["topics"])}, t)], app.s.max_batch_bytes)
    return True


def lost(resent: dict | None) -> str:
    """重答没成的原因，一句（resent：网关记的，gateway.resend）。出的错只说是哪一头的：这一句写进对话里，错误的原文里可能有别的字。"""
    state = (resent or {}).get("state")
    if state == "withdrawn":
        return f"没有发，{resent['why']}"
    if state == "failed" and resent["error_code"] == "dictionary":
        return "词典文件读不了，不知道哪些名字要换成代号，没有发"
    if state == "failed" and resent["error_code"] == "local_model":
        return "本机的模型没答上来，不知道里面有没有说到你说过别往外说的事，没有发"
    if state == "failed":
        return "出错了（" + ("云端没答，或者没好好答完" if resent["error_code"] == "cloud" else "是这边的程序") + "）"
    if state == "sending":              # 写了正在发，后面的没写成
        return "出错了（是这边的程序）"
    return "还没答完后台就重启了" if state == "interrupted" else "出错了，没发出去"


def restarted(app, conn: Connection) -> int:
    """入口启动时（recover，调用方在事务里、拿着收件的锁）：上次点了发、没答完的，那一轮记成 interrupted，卡片回到可以点的样子。什么都不发。
    两样都看：写着 sending 的每一轮（卡片可能单独删了）；点过了、连 sending 都没写成的卡片（那一轮的最后一版比点的那一下早）。
    返回几张卡片回到了可以点的样子。"""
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
    again = 0
    for r in questions(conn):
        q = r["payload"]
        if q["status"] not in (ONCE, ALWAYS):
            continue
        h = ledger.turn_head(conn, q["conversation_id"], q["turn"])
        if h["payload"]["answered_by"] == "cloud":
            continue
        if h["seq"] < r["seq"]:
            cut(h, {"by": q["status"], "learn_id": r["ext_id"]})
        again += reopen(app, conn, r["ext_id"])
    return again
