"""他问「为什么」「怎么没」「怎样才会改」的时候，当时的理由从总账里拿（docs/秘书后台.md「它为什么这样做」）：替他定的事（decisions.py）、他后来改的
（corrections.py）、那一轮的留底，照写下的字给本机模型。当时的、后来的、现在的分开写，各带日子。不用模型，不另判，不往总账里写。没留下的，就写没有留下。

  asks   他这句话是不是在问为什么、怎样才会改：只照字认。认错了，多给几行资料，别的什么也不会动
  own    问的是不是秘书自己做的事。是的，这一轮只在本机答（网关的 stay why）
  heard  上面两样，连着上一轮看：上一轮就在问为什么，这一句没说是哪一件的（「为什么不是晚上」「那怎么改」），问的还是那一件
  lines  说的是哪几件（一次最多 MOST 件）、各为什么：
           他说出名字的（named）：提醒（不管现在怎样）、记住的事（换掉的也算）、清单上的、办的事、名字、秘书发的话，和他自己说到它的那一轮；新的在前
           没说出名字的、说「刚才」「上面」「这次」的（before）：这个对话里的上一轮，和那一轮定下的；上一轮在问为什么的，是它问的那几件；
           秘书后来又说过话的，是它那一句
         哪几条提醒算是他在问的（Line.asked），也在这里定：他问秘书自己做的事、说全了名字的，上一轮刚定下的。接着说的「改到两点」照它认是哪一条（correct.near）"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import islice

from psycopg import Connection

from ..projections import errand
from ..projections.gateway_codes import TURN
from . import AUDIT_CHECK, CORRECTION, DECISION, FACT, HABIT, MESSAGE, PROACTIVE, REMINDER, SERVER, SOURCE, TRUSTED_SQL, corrections, decisions, ledger, phrase, plain, when
from .decisions import short

MOST = 3                                             # 一次说几件
SECTIONS = ("remind", "remember", "correct", "cloud")        # 一轮的过程（decisions.explain）里说得出为什么的几节

_CHANGE = "[什啥]么(?:情况|条件)|[怎咋]么?样?[^，,。.？?！!]{0,8}才|[什啥]么?[能会]让你|(?i:\\bwhat (?:would|could)\\b)"          # 怎样才会改
_WHY = re.compile("为什么|为啥|为何|干嘛|干吗|凭[什啥]么?|[怎咋]么?[没不会又还]|根据[什啥]么?|依据|理由|[什啥]么?原因|谁让你|谁说的|"
                  rf"{_CHANGE}|(?i:\bwhy\b|\bhow come\b)")
_HOW = re.compile(r"[怎咋]么?|(?i:\bhow\b|\bwhat\b)")
_CLOCK = "[0-9〇零一二两三四五六七八九十]{1,3}(?:点|:|：)[0-9〇零一二三四五六七八九十半钟整刻分]{0,5}"
# 问的是秘书自己做的事：说到它、说到它做的几样、没说是谁（「怎么没叫我」）。「你知道为什么……吗」是客气话，说的不是它
_POLITE = re.compile("你(?:知道|觉得|认为|猜|说说|说(?![过的了])|来说|看|帮|给我|告诉|解释|分析|查|想想|能|可以|会不会)|告诉我(?=[^，,。！？!?]{0,20}(?:为[什啥何]|[怎咋]))")
_OWN = re.compile(f"你(?![们好家])|刚才|刚刚|提醒|跟进|[这那]条(?=(?:现在)?(?:为[什啥何]|[怎咋]))|(?<![忘登笔标日])记(?![者录账忆号性])|定[在到成][^，。]{{0,4}}(?:{_CLOCK}|{when.PART.pattern})"
                  "|(?:^|[\\s，,。！？!?次天晚早上午])(?:为什么|[怎咋]么?)[没不又还](?:说|问|叫|告诉|通知|找)"
                  "|(?:^|[\\s，,。！？!?次天晚早上午])(?:为什么|为啥|干[嘛吗]|[怎咋]么?)(?:又|还|老|总|突然)?(?:跟我说|给我发|(?:告诉|通知|问|叫|找)我)|当成.{0,8}隐私|(?i:\\byou\\b|\\bremind)")
_BEFORE = re.compile("刚才|刚刚|上面|这次|这一次")
# 说的是哪一件以外的字：和一条提醒的字比以前先去掉（谁都会说的词 plain.core 会去）
_REST = re.compile(f"{_WHY.pattern}|{_BEFORE.pattern}|{_CLOCK}|跟进|记[住着下]|定[在到成]|会?[改换][变动到成]?|告诉|通知|没说|说过|说了|突然|[这那][么样][定做办]?|[这那](?:条|个|件事)|照[着我]?[定办做]|照[着我]|(?<=没)照|习惯|规矩|[一二两三几0-9]{{1,2}}次"
                   r"|(?i:\b(?:the|you|your|my|me|did|didn|do|don|does|not|to|is|was|it|and|of|for|about|remind|reminder|that|this|at|on|in)\b)")
# 引号里的
_QUOTED = re.compile("“[^“”]*”|‘[^‘’]*’|「[^「」]*」|『[^『』]*』|(?<![0-9A-Za-z])\"[^\"\n]*\"")


@dataclass(frozen=True)
class Line:
    """给本机模型看的一条：一件事各为什么。refs：出自总账的哪几行（{kind, seq, t}），写着理由的在前；没有留下的那一行是空的。asked：他在问的那条提醒。
    like：他没说全名字、说的几个字它都有的那条提醒（「打气那条」是「给自行车打气」，「体检」也可能不是「把体检报告发给李医生」）：只够拿来问他一句，不够照着动它。"""
    text: str
    refs: list[dict]
    asked: str | None = None
    like: str | None = None


@dataclass(frozen=True)
class Matter:
    """他问的一件。kind、id：总账里的哪一样；对话里的一轮，id 是（对话，第几轮）。at：哪时候的（毫秒），新的先说。sure：他问的就是它，不是像它的、顺带给的。
    like：他说的几个字它都有，它的名字他没说全。text：他问的那一句，办的事照它认是哪一格。"""
    kind: str
    id: str | tuple[str, int]
    at: int = field(compare=False)
    sure: bool = field(default=False, compare=False)
    like: bool = field(default=False, compare=False)
    text: str = field(default="", compare=False)


def _his(text: str) -> str:
    """去掉引号里的：别人说的「为什么」不是他问的。"""
    return _QUOTED.sub(" ", text)


def asks(text: str) -> bool:
    return bool(_WHY.search(_his(text)))


def own(text: str) -> bool:
    return bool(_OWN.search(_POLITE.sub("", _his(text))))


def heard(conn: Connection, text: str, conversation: str, turn: int) -> tuple[bool, bool]:
    """（在不在问为什么，问的是不是秘书自己做的事）。"""
    a, o = asks(text), own(text)
    if not (a and o) and (a or _HOW.search(_his(text))) and not topic(text):
        if _asked(conn, conversation, turn):
            return True, True
    if not a and _HOW.search(_his(text)) and _stands(conn, text, conversation, turn):
        return True, True
    return a, o


def _stands(conn: Connection, text: str, conversation: str, turn: int) -> bool:
    """「灯泡那条怎么定在九点」「怎么是九点」：他说的就是总账里一条提醒现在的样子，问的是它怎么来的，不是怎么做。说了是哪一条的，除了它没说别的（「灯泡的提醒怎么取消」
    不算）；没说是哪一条的，上一轮定的、刚响的那一条就在他说的这个钟点。"""
    if said := topic(text):
        return own(text) and any(m.like for m in named(conn, text, said, True, conversation, turn))
    for m in before(conn, conversation, turn, False):
        if m.kind == REMINDER and m.sure:
            p = ledger.head(conn, REMINDER, m.id)["payload"]
            due = datetime.fromtimestamp(p["due_ms"] / 1000, when.zone(p["tz"]))
            if any(w.kind == "C" and (w.v.h % 12, w.v.m) == (due.hour % 12, due.minute) for w in phrase.words(phrase.norm(text), due.date())):
                return True
    return False


def topic(text: str) -> set[str]:
    """他说的是哪一件：去掉问的字、说时间的字、谁都会说的词，剩下的两个字两个字。"""
    return _pairs(_REST.sub(" ", text))


def _pairs(text: str) -> set[str]:
    return plain.pairs([x for w in text.split() for x in plain.core(w)])


def _fit(said: set[str], line: str) -> float:
    """line 说的是不是他问的那一件：一样的有几成（短的那一边算），一处一样的都没有是 0。"""
    mine = _pairs(line)
    return len(said & mine) / min(len(said), len(mine)) if said & mine else 0


def lines(conn: Connection, question: str, words: list[str], conversation: str, turn: int, now: datetime, his: bool) -> list[Line]:
    """这一轮问的几件各为什么。words：这一轮搜的词和别的说法，照他的字一件都找不到才用它们再找。his：问的是秘书自己做的事（heard）：
    什么都没留下的，也有一行：没有留下。问别的「为什么」、没说到哪一件的：空的。"""
    got = matters(conn, question, words, conversation, turn, his)
    sure = {m.id for m in got if m.sure and m.kind == REMINDER}
    out = [*islice((replace(x, asked=m.id if m.id in sure else None, like=m.id if m.like and m.id not in sure else None) for m in dict.fromkeys(got) if (x := _line(conn, m, now))), MOST)]
    if out or not his:
        return out
    about = short("…".join(plain.core(_REST.sub(" ", question)))) if topic(question) else ""
    return [Line((f"关于「{about}」没有留下为什么的记录" if about else "这件事没有留下为什么的记录") + ("" if got or not about else "：提醒、记住的事、你跟我说过的话里都没找到它，所以说不出为什么"), [])]


# ───────────── 他问的是哪几件 ─────────────

def matters(conn: Connection, question: str, words: list[str], conversation: str, turn: int, his: bool) -> list[Matter]:
    said = topic(question)
    got = named(conn, question, said, his, conversation, turn)
    last = _asked(conn, conversation, turn) if his and said and not got else None
    same = not said or bool(last) and _fit(said, last) >= 0.5         # 没说是哪一件：剩下的字上一句里也有（「你怎么没早点问我」以后「那怎样你才会早点问」），是还在问那几件
    on = same or bool(last) and bool(re.search(_CHANGE, _his(question)))          # 问怎样才会改、说的又哪一件都对不上：也给上一句问的那几件，不算他在问的
    if not got and not on and his:
        got = named(conn, question, topic(" ".join(words)), his, conversation, turn)
    more = before(conn, conversation, turn, not said) if his and (_BEFORE.search(question) or on) else []
    return [*got[:MOST - 1], *(more if same or not on else [replace(m, sure=False) for m in more])] if more else got


def _asked(conn: Connection, conversation: str, turn: int) -> str | None:
    """这个对话里的上一句，它也是在问秘书为什么的（那一轮给过依据）。"""
    q = _last(conn, conversation, turn)
    h = q and q["kind"] == MESSAGE and ledger.turn_head(conn, conversation, q["payload"]["turn"])
    return q["payload"]["text"] if h and h["payload"].get("why") else None


def named(conn: Connection, question: str, said: set[str], his: bool, conversation: str, turn: int) -> list[Matter]:
    """他说出名字的（said：topic），字对得上一半的才算。his：问的是秘书自己做的事：一件都没有的，只对上一点的也算；他自己说到它的那几轮也算。"""
    if not said:
        return []
    things = _things(conn, question)
    fits = [(m, 1.0 if m.kind == decisions.NAME else _fit(said, text)) for m, text in things]
    well = any(f >= 0.5 for _, f in fits)
    asked = topic(question) if own(question) else set()       # 问的是秘书自己做的事，那条提醒自己的字又都在他这一句里的，才是他在问的那一条（sure）：问体检的，不是「把体检报告发给李医生」
    full = {m for m, text in things if (mine := _pairs(text)) and mine <= asked}
    part = {m for m, text in things if m.kind == REMINDER and asked and asked <= _pairs(text)}
    got = [replace(m, sure=m in full, like=m in part) for m, f in fits if f >= 0.5 or f and his and not well]
    whole = {m for m, text in things if text and phrase.norm(text) in phrase.norm(question)}      # 他一字不差说出来的在前：里面的几个名字别把它挤掉
    here = {x for m in got for x in _within(conn, m)}
    turns = [x for x in _turns(conn, said, conversation, turn) if x[0].id not in here] if his else []
    first = sorted([*got, *(m for m, ran in turns if ran)], key=lambda m: (m not in whole, -m.at))
    return [*first, *(m for m, ran in turns if not ran)]


def _things(conn: Connection, question: str) -> list[tuple[Matter, str]]:
    """秘书这边的每一样：（哪一样，认它用的字）。它为一条提醒说的话不另算。"""
    out = [(Matter(REMINDER, r["id"], r["at"]), r["text"]) for r in conn.execute(
        "SELECT c.reminder_id AS id, c.text, (r.payload->>'created_ms')::bigint AS at FROM chat_reminders c JOIN records r ON r.seq = c.record_seq WHERE r.erased_by IS NULL")]
    out += [(Matter(r["kind"], r["ext_id"], ledger.ms(r["t"])), r["text"]) for r in conn.execute(
        "SELECT kind, ext_id, payload->>'line' AS text, min(t_event) AS t FROM records WHERE source_id = %s AND kind = ANY(%s) AND device_id = %s AND erased_by IS NULL"
        " GROUP BY 1, 2, 3", (SOURCE, [FACT, HABIT], SERVER))]
    out += [(Matter(AUDIT_CHECK, r["id"], ledger.ms(r["t"])), r["text"]) for r in conn.execute(
        "SELECT payload->>'item_id' AS id, payload->>'item' AS text, max(t_event) AS t FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
        " AND erased_by IS NULL GROUP BY 1, 2", (SOURCE, AUDIT_CHECK, SERVER))]
    out += [(Matter(errand.DOC, errand.id_of(r["ext_id"]), ledger.ms(r["t_event"]), text=question), r["text"]) for r in conn.execute(
        "SELECT ext_id, t_event, payload->>'said' AS text FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL", (errand.SOURCE, errand.SAID))]
    out += [(Matter(PROACTIVE, r["ext_id"], ledger.ms(r["t_event"])), r["text"]) for r in conn.execute(
        "SELECT DISTINCT ON (ext_id) ext_id, t_event, payload->>'text' AS text FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'reminder_id' IS NULL ORDER BY ext_id, seq DESC", (SOURCE, PROACTIVE, SERVER))]
    asked = phrase.norm(question)
    return out + [(Matter(decisions.NAME, d["detail"]["name"], d["created_ms"]), "") for d in decisions.listing(conn, point=decisions.NAME, limit=10_000)["decisions"]
                  if phrase.norm(d["detail"]["name"]) in asked]


def _within(conn: Connection, m: Matter) -> set[tuple[str, int]]:
    """一条提醒、记住的一条，它的为什么里已经说到的那几轮：定它的，他改它的。"""
    where = {REMINDER: "reminder_id", FACT: "memory_id", HABIT: "memory_id"}.get(m.kind)
    if where is None:
        return set()
    ds = decisions.listing(conn, limit=200, **{where: m.id})["decisions"]
    ks = [r["payload"]["where"] for r in corrections.heads(conn, f" AND r.payload->>'{where}' = %s", (m.id,))]
    return {(d["conversation_id"], d["turn"]) for d in ds if d["turn"]} | {(w["conversation_id"], w["turn"]) for w in ks if w["by"] == "chat"}


def _turns(conn: Connection, said: set[str], conversation: str, turn: int) -> list[tuple[Matter, bool]]:
    """他自己说到它的几轮，新的在前：（哪一轮，那一轮另看没看有没有要建的提醒）。问为什么的、这一轮和后面的不算。"""
    rows = conn.execute(f"SELECT r.t_event, r.payload FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL AND {TRUSTED_SQL} ORDER BY r.seq DESC",
                        (SOURCE, MESSAGE)).fetchall()
    out = []
    for r in rows:
        p = r["payload"]
        if (p["conversation_id"] != conversation or p["turn"] < turn) and not asks(p["text"]) and _fit(said, p["text"]) >= 0.5 and (
                h := ledger.turn_head(conn, p["conversation_id"], p["turn"])) and not h["payload"].get("why"):
            out.append((Matter(TURN, (p["conversation_id"], p["turn"]), ledger.ms(r["t_event"])), bool((h["payload"].get("remind_check") or {}).get("ran"))))
    return out


def _last(conn: Connection, conversation: str, turn: int) -> dict | None:
    """这个对话里这一轮以前的最后一句：他说的，或者秘书主动说的。"""
    return conn.execute(
        f"SELECT r.kind, r.ext_id, r.t_event, r.payload FROM records r WHERE r.source_id = %s AND r.kind = ANY(%s) AND r.payload->>'conversation_id' = %s AND r.erased_by IS NULL"
        f" AND {TRUSTED_SQL} AND (r.kind = %s OR (r.payload->>'turn')::int < %s) ORDER BY r.t_event DESC, r.seq DESC LIMIT 1",
        (SOURCE, [MESSAGE, PROACTIVE], conversation, PROACTIVE, turn)).fetchone()


def before(conn: Connection, conversation: str, turn: int, bare: bool) -> list[Matter]:
    """这个对话里的上一轮，和那一轮定下的几样。bare：他没说是什么事的（「你怎么这么定」），那一轮什么都没定，再加这个对话里最近定了什么的那一轮
    （只是给他看，不算他在问的）。上一轮在问为什么的：它问的那几件。秘书在上一轮以后又说过话的：它那一句。"""
    last = _last(conn, conversation, turn)
    if last is None:
        return []
    p, at = last["payload"], ledger.ms(last["t_event"])
    if last["kind"] == PROACTIVE:
        return [Matter(REMINDER, p["reminder_id"], at, True) if p.get("reminder_id") else Matter(PROACTIVE, last["ext_id"], at)]
    if (h := ledger.turn_head(conn, conversation, p["turn"])) and h["payload"].get("why"):
        plan = h["payload"]["plan"]
        return matters(conn, p["text"], [*plan["keywords"], *plan["also"]], conversation, p["turn"], True)
    made = [d for d in decisions.listing(conn, conversation_id=conversation, limit=200)["decisions"] if d["turn"] and d["turn"] < turn]
    turns = [p["turn"], *([made[0]["turn"]] if bare and made and made[0]["turn"] != p["turn"] else [])]
    return [m for n in turns for m in (Matter(TURN, (conversation, n), at), *(
        Matter(REMINDER, d["reminder_id"], at, n == p["turn"]) if d["reminder_id"] else Matter(FACT if d["memory_id"].startswith("f") else HABIT, d["memory_id"], at)
        for d in made if d["turn"] == n and (d["reminder_id"] or d["memory_id"])))]


# ───────────── 一件事各为什么 ─────────────

def _day(ms: int, now: datetime) -> str:
    return when.day_time(datetime.fromtimestamp(ms / 1000, now.tzinfo), now)


def _ref(kind: str, seq: int, ms: int) -> dict:
    return {"kind": kind, "seq": seq, "t": datetime.fromtimestamp(ms / 1000).astimezone().isoformat()}


def _line(conn: Connection, m: Matter, now: datetime) -> Line | None:
    """一件事的那一条；没留下什么的：None。"""
    if m.kind == TURN:
        return _turn(conn, *m.id, now)
    text, refs = {REMINDER: _reminder, FACT: _memory, HABIT: _memory, AUDIT_CHECK: _checked, errand.DOC: _errand, PROACTIVE: _message, decisions.NAME: _name}[m.kind](conn, m, now)
    return Line("。".join(text), refs) if refs else None


def _decided(ds: list[dict], now: datetime) -> tuple[list[str], list[dict]]:
    """几条决定（decision_obj，先定的在前），各是哪天定的、当时的依据，后面跟着他改的。"""
    text, refs = [], []
    for d in ds:
        text.append(f"{_day(d['created_ms'], now)} 定的：{d['chose']}（当时的依据：{d['why']}）" if d["why"] else f"{_day(d['created_ms'], now)} 定的：{d['chose']}")
        refs.append(_ref(DECISION, d["seq"], d["created_ms"]))
    return text, refs


def _ways(changes: Iterable[str | None]) -> list[str]:
    """怎样能改（decisions.change），写明这几句说的是这个，和「它替你定的」那一页一样；一样的只写一遍。"""
    got = [*dict.fromkeys(x for x in changes if x)]
    return [f"怎样能改：{got[0]}", *got[1:]] if got else []


def _changes(conn: Connection, where: str, id: str, now: datetime) -> tuple[list[str], list[dict]]:
    """他后来改的（更正记录，先改的在前）：哪天、改了什么；在对话里说的，带那一句原话。"""
    text, refs = [], []
    for r in sorted(corrections.heads(conn, f" AND r.payload->>'{where}' = %s", (id,)), key=lambda r: r["payload"]["created_ms"]):
        p, w = r["payload"], r["payload"]["where"]
        said = ledger.question(conn, w["conversation_id"], w["turn"]) if w["by"] == "chat" else None
        text.append(f"{_day(p['created_ms'], now)} {corrections.phrase(p)}" + (f"，你说的是「{short(said['payload']['text'])}」" if said else ""))
        refs += [_ref(CORRECTION, r["seq"], p["created_ms"]), *([corrections.ref(said)] if said else [])]
    return text, refs


def _since(conn: Connection, ds: list[dict], now: datetime) -> tuple[list[str], list[dict]]:
    """依据里引着的记住的事，后来怎么了（decisions.since_then）。没变的不写。"""
    text, refs = [], []
    for d in ds:
        for x in d["refs"]:
            if x["kind"] in (FACT, HABIT) and (e := decisions.wording(conn, x["id"], ledger.by_seq(conn, d["seq"])["t_captured"])):
                later, r = decisions.since_then(conn, e, now.tzinfo)
                if later:
                    text.append(f"那时候照的「{e['line']}」，{later}")
                    refs += [corrections.ref(r)] if r else []
    return list(dict.fromkeys(text)), refs


def _reminder(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    """一条提醒：为什么有、为什么是这个时候，他后来改的，为什么没说，现在怎么样，怎样能改。"""
    h = ledger.head(conn, REMINDER, m.id)
    ds = decisions.listing(conn, reminder_id=m.id, limit=200)["decisions"][::-1]
    said, refs = _decided(ds, now)
    changed, more = _changes(conn, "reminder_id", m.id, now)
    since, wrote = _since(conn, ds, now)
    state, how, _ = corrections.state(h["payload"], now, corrections.causes(conn, [m.id]))
    said += [*changed, *since]
    if not said:
        return [], []
    end = _ways(d["change"] for d in ds)
    return [f"提醒「{h['payload']['text']}」", *said, f"现在：{state}（{how}）", *end], [*refs, *more, *wrote, corrections.ref(h)]


# 记住的一条没有决定记录的：不是照他说的话记的，是他自己写的（origin.by）
FROM = {"written": "你自己写的", "edited": "你自己改成这样的"}


def _memory(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    """记住的一条：哪天记下的、为什么，那时候的字，后来改成了什么。"""
    ds = decisions.listing(conn, memory_id=m.id, limit=200)["decisions"][::-1]
    vs = ledger.versions(conn, m.kind, m.id)
    if not vs:
        return [], []
    first, last = (ledger.memory_entry(r) for r in (vs[0], vs[-1]))
    said, refs = _decided(ds, now)
    if not ds:
        said = [f"{_day(first['created_ms'], now)} 记下的「{first['line']}」（{FROM.get(first['origin']['by'], '是怎么来的没有留下')}）"]
    changed, more = _changes(conn, "memory_id", m.id, now)
    later, r = decisions.since_then(conn, first, now.tzinfo)
    end = _ways(d["change"] for d in ds[-1:] if last["status"] == "active")
    return [f"{decisions.label(m.kind)}：「{first['line']}」", *said, *changed, *([later] if later else []), *end], [*refs, *more, corrections.ref(vs[0]), *([corrections.ref(r)] if r else [])]


def _checked(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    """检查清单上的一条：最近说了的那一次，最近没说的那一天。最近几次没看成的，先说这个：没看成不是看了没事。"""
    ds = [decisions.decision_obj(r) for r in conn.execute(
        "SELECT seq, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL AND payload->>'check_id' = %s ORDER BY seq DESC LIMIT 1",
        (SOURCE, DECISION, SERVER, m.id))]
    quiet = decisions.quiets(conn, item=m.id, limit=1)
    failed = conn.execute(
        "SELECT seq, t_event, payload->>'item' AS item FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL AND payload->>'item_id' = %s AND payload->>'error' IS NOT NULL"
        " AND seq > (SELECT coalesce(max(seq), 0) FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND payload->>'item_id' = %s AND payload->>'error' IS NULL) ORDER BY seq",
        (SOURCE, AUDIT_CHECK, SERVER, m.id) * 2).fetchall()
    said, refs = _decided(ds, now)
    if failed:
        since = _day(ledger.ms(failed[0]["t_event"]), now)
        said.insert(0, f"{since}{' 起' if len(failed) > 1 else ''}看「{failed[-1]['item']}」{f'的 {len(failed)} 次' if len(failed) > 1 else ''}出错了，没看成，所以没告诉你：不是看了没事")
        refs.insert(0, corrections.ref({**failed[-1], "kind": AUDIT_CHECK}))
    for d in quiet:
        said.append(f"{d['chose']}（{d['why']}）")
        refs += [_ref(AUDIT_CHECK, d["seq"], d["created_ms"])]
    end = _ways(d["change"] for d in quiet)
    return [*said, *end], refs


def _errand(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    """办的一件事：每一处为什么（最多 8 处，他说到的那几格在前，再是没问他就做的、猜的），他后来改的跟在那一处后面。按过、没有决定记录的几下（loose）指着那一步。"""
    text, refs = [], []
    for d in sorted(decisions.of_errand(conn, m.id)["decisions"], key=lambda d: (d["detail"].get("on") or "\n") not in m.text)[:8]:
        said, wrote = _decided([d], now)
        text += [*said, *(f"{_day(k['created_ms'], now)} {k['line']}" for k in d["corrections"])]
        refs += [_ref(errand.STEP, d["seq"], d["created_ms"])] if d["id"].startswith("errand/") else wrote
    return ["你让我办的那件事", *text] if text else [], refs


def _message(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    """秘书说的一句：为什么说。"""
    ds, h = decisions.listing(conn, message_id=m.id, limit=200)["decisions"][::-1], ledger.head(conn, PROACTIVE, m.id)
    said, refs = _decided(ds, now)
    return [f"{_day(ledger.ms(h['t_event']), now)} 我说的「{short(h['payload']['text'])}」", *said, *_ways(d["change"] for d in ds[-1:])] if ds else [], refs


def _name(conn: Connection, m: Matter, now: datetime) -> tuple[list[str], list[dict]]:
    (d,) = [d for d in decisions.listing(conn, point=decisions.NAME, limit=10_000)["decisions"] if d["detail"]["name"] == m.id]
    said, refs = _decided([d], now)
    return [*said, *_ways([d["change"]])], refs


def _turn(conn: Connection, conversation: str, n: int, now: datetime) -> Line | None:
    """他说的一句，那一轮提醒、记住、改、发不发云端各是怎么定的（出错了没查成也写在里面）。"""
    q, h = ledger.question(conn, conversation, n), ledger.turn_head(conn, conversation, n)
    parts = [f"{s['title']}：{'；'.join(s['lines'])}" for s in decisions.turn_lines(conn, conversation, n) if s["key"] in SECTIONS]
    if not (q and h and parts):
        return None
    p = h["payload"]
    parts += [decisions.NO_CLOUD] if p.get("no_cloud") else [x] if (x := decisions.CHANGE_STAY.get(p.get("stay"))) else []
    return Line(f"{_day(ledger.ms(q['t_event']), now)} 你说「{short(q['payload']['text'])}」，那一轮：" + "。".join(parts), [corrections.ref(h), corrections.ref(q)])
