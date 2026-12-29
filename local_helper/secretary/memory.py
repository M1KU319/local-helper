"""秘书记住的事（docs/秘书后台.md「它记住什么」）：关于你（chat.fact，事实）和你的习惯（chat.habit，你要它照着办的做法）。

存：每一条是总账里的一个编号（f12、h3），每改一次写一版（只增不改），记在入口 dev_secretary 名下。一版里有：
  line      给人看的一句（「妈妈叫王芳」「邮件都用英文回」）
  section   关于你分在哪一节（SECTIONS，或你在文件里自己加的标题）；习惯没有固定的节
  values    这一句里要换代号的值 [{value, type}]：人名、地名、机构、证件号、电话、卡号、住址、日期。发云端之前按它们换代号
            （values() 交给 Pseudonymizer：换的时候先认它们，发出前最后一查也认）；换掉、去掉、改掉的那些版里的也换。None：还没填
            （你亲手写、亲手改的，模型列的在这一句里对不上的，等本地模型填），没填的这一条不进任何发给云端的东西
  tries     values 填了几次没填上（没填上过、改过字的才有）。到 TRIES 次就不再填，告诉他是哪一条；改了字从头来
  rule      习惯管到程序定的哪一样（rules.py：没说几点的提醒定在几点、主动消息的时段、每天几条）；不是这几样的、关于你的是 None
  hush      这一句里有没有别往外说的意思（sensitive.assess，本机 Agent 看过）。true：不进任何发给云端的东西；None：还没看过，也不进。
            照着它写出来的东西（提醒、答的一轮）也跟着它（consent.written）
  heard     改掉了的几句里有没有：哪一版的 seq → true、false（heed）
  origin    这一句是谁写的：said（你在对话里说的，带对话、轮次、你那句话的编号；你又说了一遍时记最新的那句）、edited（你
            亲手改的：在文件里，或在 App「记住的事」那一页）、written（你亲手写的，同样两处）、learned（你答了“以后都
            这样吗”，learn.py，带那次的编号）
            亲手写的一句，两个文件里以前有过一字不差的（从一个文件剪到另一个的、去掉以后又写回来的，只添了个句号的，改走又改回来的，Before）：
            是同一条，origin、said_in 接着那一条的
  said_in   这一条是在哪一轮说的（App 在那一轮下面显示“记下了”；又说了一遍是最新那一轮）；亲手写的、学来的没有
  moved_from 这一句是从哪几条挪来的：[{id, seq}]，编号和那时候的那一版；路上改了字、行尾带着旧编号的也算，没挪过的是空的。你把这一条改成了
            别的哪一条的那句，从那一版起是那一条的（接着改字，还是）。按编号彻底删一条时，挪来的、挪去的一起删（erase._same_memory）
  seen      这一条的内容出自哪里（consent.pack）：说过它的每一轮、每一件办的事，它换掉的旧的那条（自己和它的出处）也算。只加不换，你改了字也还在；
            亲手新写的是空的。有一处不能发，这一条就不发（consent.carried）
  status    active（在用）、replaced（被 replaced_by 那一条换掉了）、removed（不用了：removed_by 是 undo（你撤销了“记下了”）、
            file（你在文件里删了这一行）或 app（你在 App 那一页点了“不用了”））
  cause     这一版是怎么来的：said（你说的那句话，换掉别的那条时带 entry：新的那条）、file（读回文件）、app（App 那一页，
            带设备）、undo（撤销“记下了”，带设备）、fill（本地模型填了 values，顺带认了 rule）、learned（你答了“是”）
字段名避开检索收的那些（text、summary、title、name……）：记住的事不进全文检索和向量，只从这里读。
手写资料由本机 Agent 识别来源隐私和限制范围。派生材料只能保护自身，不改变授权。
有一条还没看过、没填好（unseen），
或者有一个文件没读成（unread）：打开着的授权这会儿都不算数（consent.sendable）。授权打开只认他点的，一句话打不开；这一行删了、撤销了，授权也不会自己变回打开。

两个文件（Settings.about_me、Settings.habits，你用 Obsidian 改，不进 git）由总账里在用的条目写出来：一行一条，行尾是
Obsidian 的块编号（^f12），文件最末一行是版次（handfile.py，「%% 第 42 版 %%」）。每一版写了哪几条记在表 memory_exports 里
（编号和摘要，不存原文；最开头的文档属性只在文件里有，存原文），先记表、再换文件。读回（sync）照文件自己带的版次比（read_back）：和那一版不一样的才是你改的——改了字的写一版
edited，少了的标成 removed（file），没编号的新行建一条 written；那一版以后程序才加的，你还没见过，不算你删的。然后重写文件（给新行加上
编号）。断在哪一步，下次读回的结果都一样。你写的字，要么记进总账，要么告诉你没收：认不出的写法也当成一条；写在彻底删过的编号上的，分不清
是不是删掉的那句，不收，说给你听（push）。改、删的是它记下的（你说的、学来的）：
另写一条更正记录（corrections.py）；删了、撤销了又写回来，那条更正不再算数。什么时候读回：入口每一轮用记忆以前、每次心跳、每次写文件
以前、App 取「记住的事」那一页时；8090 的问答（/v1/gateway/ask）和两个读接口用以前也读回；网关一轮开头、发给云端重答以前、./do 问
Gemini 以前读回一次（unread），有没读成的就不照打开着的授权发。
读回和写都拿着 MEMORY_LOCK（跨进程，删除命令也拿），一次只有一个在改。填 values（fill）另外做，不挡着一轮回答：入口有一个后台任务，
读回、改了记忆就叫醒它（server.fills），心跳自己填一次；问本地模型时不拿着锁。
App 那一页改一句、去掉、加一条（edit、add）：等于在文件里改这一行、删这一行、加一行，和读回走同一段（rewritten、dropped、written）；
改和去掉带着你看到的那一句，和现在的不一样就不写，给你看现在的（Changed）。

用：gateway.py 每一轮挑相关的几条关于你（本地模型挑资料时一起挑）和全部习惯，换代号以后发云端；本地筛提醒、找跟进、
到点的跟进、看清单、筛口述备忘的提示词带上能发的习惯，和这件事提到了的（consent.offer；一条都没有时用不带习惯的那一份），模型说照着哪条办的（habit），
程序认过它确实在用，决定记录的依据才写 habit（decisions.follow）。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cached_property
from pathlib import Path
from typing import Callable, Iterable, Iterator, get_args

from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .. import erase, handfile, sensitive
from ..blobstore import BlobStore
from ..errors import where
from ..ingest import LEDGER_LOCK
from ..pseudonym import OTHER, fold, normalize
from ..contracts import Conflict, Privacy, ValueType
from ..model_types import BadAnswer, ContextLimit, ModelUnavailable, NotPermitted, schema
from . import CORRECTION, FACT, HABIT, SERVER, SOURCE, authority, consent, corrections, decisions, inputs, ledger, people, period, rules, standing
from .plain import undated

log = logging.getLogger("local_helper.secretary")
MEMORY_LOCK = 727276            # 读回、写这两个文件、改记忆时拿的锁（ONE_ENTRANCE 是 727275）
KINDS = (FACT, HABIT)
TYPE = {FACT: "fact", HABIT: "habit"}
KIND = {v: k for k, v in TYPE.items()}
PREFIX = {FACT: "f", HABIT: "h"}
SECTIONS = ("身份", "家人和朋友", "住处和联系方式", "健康", "工作和学习", "其他")
REST = SECTIONS[-1]             # 关于你、没说在哪一节的，记在这一节
MAX_LINE = 200                  # App 里写的一句最多多少字
VALUE_TYPES = get_args(ValueType)
ORIGINS = {"said": "你说的", "edited": "你亲手改的", "written": "你亲手写的", "learned": "学来的", "tool": "本机授权工具记录的"}
LABEL = {FACT: "关于你", HABIT: "你的习惯"}
HEAD = {
    FACT: "> 秘书记着的关于你的事，一行一条。直接改字、删行、加行都行（加在哪一节都行，也可以自己加标题），秘书下次用之前会读回去；"
          "行尾的 ^f12 是编号，别改，新加的行不用写。删一行只是“不用了”；要彻底删除用 local-helper erase memory 编号 --execute"
          "（docs/秘书后台.md「它记住什么」）。",
    HABIT: "> 秘书照着办的你的习惯，一行一条。直接改字、删行、加行都行，秘书下次用之前会读回去；行尾的 ^h3 是编号，别改，"
           "新加的行不用写。删一行只是“不用了”；要彻底删除用 local-helper erase memory 编号 --execute"
           "（docs/秘书后台.md「它记住什么」）。",
}
_THREAD, _FILLING = threading.Lock(), threading.Lock()


@dataclass
class Files:
    """记忆要用的几样：库、文件库、一批最多多少字节、两个文件。入口和删除命令都照 Settings 建。
    入口另给两个：failed，记进总账以后文件没写成时叫它（publish）；tell，有事要告诉用户时叫它（哪一样毛病，一句话）。"""
    pool: ConnectionPool
    blobs: BlobStore
    max_bytes: int
    about_me: Path
    habits: Path
    failed: Callable[[Exception], None] | None = None
    tell: Callable[[str, str], object] | None = None

    def path(self, kind: str) -> Path:
        return self.about_me if kind == FACT else self.habits


# ───────────── 读 ─────────────

entry, entry_obj = ledger.memory_entry, ledger.memory_obj


def heads(conn: Connection, kinds=KINDS) -> list[dict]:
    """每一条的当前版本（不管在不在用），按建的先后。"""
    rows = conn.execute(
        "SELECT DISTINCT ON (r.kind, r.ext_id) r.seq, r.kind, r.ext_id, r.t_event, r.payload FROM records r"
        " WHERE r.source_id = %s AND r.kind = ANY(%s) AND r.device_id = %s AND r.erased_by IS NULL"
        " ORDER BY r.kind, r.ext_id, r.t_captured DESC, r.seq DESC", (SOURCE, list(kinds), SERVER)).fetchall()
    return sorted((entry(r) for r in rows), key=lambda e: (e["created_ms"], _num(e["id"])))


def active(conn: Connection, kinds=KINDS) -> list[dict]:
    return [e for e in heads(conn, kinds) if e["status"] == "active"]


def head(conn: Connection, kind: str, mid: str) -> dict | None:
    r = conn.execute("SELECT r.seq, r.kind, r.ext_id, r.t_event, r.payload FROM records r WHERE r.source_id = %s"
                     " AND r.kind = %s AND r.ext_id = %s AND r.device_id = %s AND r.erased_by IS NULL"
                     " ORDER BY r.t_captured DESC, r.seq DESC LIMIT 1", (SOURCE, kind, mid, SERVER)).fetchone()
    return entry(r) if r else None


def kind_of(mid: str) -> str | None:
    return FACT if mid.startswith("f") else HABIT if mid.startswith("h") else None


def ever(conn: Connection, kind: str) -> set[str]:
    """这一种用过的所有编号：在总账里的（含彻底删了的行，它们留着编号）和拒收名单里的。"""
    return {r["ext_id"] for r in conn.execute(
        "SELECT ext_id FROM records WHERE source_id = %s AND kind = %s UNION SELECT ext_id FROM tombstones"
        " WHERE source_id = %s AND kind = %s", (SOURCE, kind, SOURCE, kind))}


def _num(mid: str) -> int:
    return int(mid[1:]) if mid[1:].isdigit() else 0


_MARKS = re.compile(r"[\s，。、；：！？…“”‘’「」『』《》〈〉【】()\[\]\"',.;:!?—·]+")


def bare(s: str) -> str:
    """一句话去掉空白、标点，全角半角算一样。夹在两个数字中间的不去：1.5 和 15、8:30 和 830 不是一样的。"""
    s = normalize(s)
    return _MARKS.sub(lambda m: m[0] if s[:m.start()][-1:].isdigit() and s[m.end():][:1].isdigit() else "", s)


def alike(a: str, b: str) -> bool:
    """两句是不是同一句：去掉空白、标点以后一个字不差（bare）。"""
    return bare(a) == bare(b)


def privacy_key(line: str) -> str:
    """The existing file equality rule, independent of the calendar suffix."""
    body = shown(period.unmarked(line))
    return bare(body) or body


def for_turn(conn: Connection) -> tuple[list[dict], list[dict]]:
    """一轮发云端能用的：（values 已填的关于你，以前的也在里面、写明了是以前的（facts）；在用、values 已填的习惯）。说到“发不发出去”的（hush）不发：
    那是对这台电脑说的，云端用不上；还没看过有没有这个意思的也不发。"""
    reviewed = {seq for versions in consent.written(conn).values() for seq, _, stay in versions if stay is False}
    ready = [e for e in [*facts(conn), *habits(conn)]
             if e["seq"] in reviewed and e["values"] is not None and e.get("hush") is False]
    return [e for e in ready if e["kind"] == FACT], [e for e in ready if e["kind"] == HABIT]


def unseen(conn: Connection, after: int = 0) -> bool:
    """在用的记住的事里有没有还没看过的：没看过有没有别往外说的意思，或者里面的名字还在填（填了 TRIES 次没填上的不等了，它自己照旧不发）。
    after：只看总账这一行以后写的。"""
    return any(e["seq"] > after and (e.get("hush") is None or filling(e)) for e in active(conn))


def filling(e: dict) -> bool:
    """values 还没填、还要再填。"""
    return e["values"] is None and e.get("tries", 0) < TRIES


def unrelated(e: dict) -> bool:
    """在用的一件事实，里面的人名还没看过是他的谁（values 里没有 who）、还要再看。"""
    return e["kind"] == FACT and e["status"] == "active" and e.get("tries", 0) < TRIES and any(v["type"] == people.PERSON and "who" not in v for v in e["values"] or ())


def values(conn: Connection) -> list[tuple[str, str]]:
    """发云端以前要换代号的值（类别，原文），后写的在前：没彻底删的每一版里的都算，不管在不在用——换掉、去掉、改掉的那句里的名字、住址
    一样是隐私。哪一版都没填上的一句，不知道里面哪些是名字：整句当一个值（备注里引着它）。"""
    rows = conn.execute("SELECT ext_id, payload->>'line' AS line, payload->'values' AS values FROM records WHERE source_id = %s AND kind = ANY(%s)"
                        " AND device_id = %s AND erased_by IS NULL ORDER BY t_captured DESC, seq DESC", (SOURCE, list(KINDS), SERVER)).fetchall()
    filled = {(r["ext_id"], r["line"]) for r in rows if r["values"] is not None}
    return list(dict.fromkeys(x for r in rows for x in (
        [(v["type"], v["value"]) for v in r["values"]] if r["values"] is not None else
        [(OTHER, r["line"])] if (r["ext_id"], r["line"]) not in filled else [])))


def habits(conn: Connection) -> list[dict]:
    """在用的习惯（本地模型看真名，没填 values 的也带），没到日子的（period.py）不算；他不许的在前面。进本地模型提示词的是 for_model 挑过的。"""
    return _bans_first([e for e in governing(conn) if not period.coming(e["line"])])


def governing(conn: Connection) -> list[dict]:
    """在用的习惯，和说好了以后哪天才开始的：那天以后的事照那一条定（rules.choose 看的是那件事在哪天）。管着程序同一样的几条（平常的一条、几条例外），照写下的
    先后排：一样具体的照后说的。只管哪一类事的，带上这一句是什么时候写下的（wrote，rules.Ways.about）。"""
    return _ordered(conn, active(conn, (HABIT,)))


def _ordered(conn: Connection, out: list[dict]) -> list[dict]:
    kinds = Counter(e["rule"]["kind"] for e in out if e["rule"])
    many = [i for i, e in enumerate(out) if e["rule"] and (kinds[e["rule"]["kind"]] > 1 or rules.topic(e["rule"].get("on")))]
    for i, e in zip(many, sorted(({**out[i], "wrote": wrote(conn, out[i])} for i in many), key=lambda e: (e["wrote"], _num(e["id"])))):
        out[i] = e
    return out


def _bans_first(entries: list[dict]) -> list[dict]:
    """他不许的在前面。"""
    return sorted(entries, key=lambda e: not policy(e))


def watches(e: dict) -> bool:
    """一条习惯是到了什么情况要告诉他的（「房东要是回邮件了就告诉我」）：记它的时候问过本机模型（standing.py），记在 terms。"""
    terms = e.get("terms") or {}
    return terms.get("kind") == standing.TELL and "watch" not in terms


def _limit(e: dict) -> dict | None:
    old = rules.known(e.get("rule"))
    return rules.constraint(e) or (old if old and old["kind"] in ("hours", "daily") else None)


def policy(e: dict) -> bool:
    """只有存储的条款和有效限制才是策略。未知旧行不享有策略本身的授权例外。"""
    return e["kind"] == HABIT and bool((e.get("terms") or {}).get("kind") == standing.BAN
                                       or authority.scope(e) or _limit(e))


def banned(e: dict) -> bool:
    """防止自动覆盖。未分类的习惯也保留原文，但不据此推导任何受限工具。"""
    if policy(e):
        return True
    if e["kind"] != HABIT or rules.known(e.get("rule")):
        return False
    return (e.get("terms") or {}).get("kind") not in (*standing.KINDS, standing.WATCH, standing.DEPENDENCY)


def enforcement(e: dict) -> str | None:
    if not banned(e):
        return None
    if authority.scope(e) or _limit(e):
        return "enforced"
    return "recorded" if policy(e) and (e.get("terms") or {}).get("enforcement") == "recorded" else "clarify"


def ban_info(e: dict) -> dict | None:
    if not policy(e):
        return None
    rule = _limit(e) or {}
    start, end = period.spans(e["line"])
    return dict(enforcement=enforcement(e), applicability=authority.applicability(e),
                deny=sorted(authority.scope(e)), starts=start and start.isoformat(), ends=end and end.isoformat(),
                daily=rule.get("n"), weekdays=(rule.get("on") or {}).get("days"),
                hours={k: rule.get(k) for k in ("start", "end")} if rule.get("kind") == "hours" else None)


@dataclass
class BanStates:
    """仅供签名读回。按本次请求的宿主时间投影一次，不写入总账，不给历史版本加当前状态。"""
    conn: Connection
    now: datetime
    hours: tuple[int, int]
    daily: int

    @cached_property
    def snapshot(self) -> tuple[set[int], dict]:
        entries = heads(self.conn, (HABIT,))
        live = _ordered(self.conn, [e for e in entries if e["status"] == "active"])
        now = self.now
        window, _ = rules.window(live, self.hours, now.date())
        daily, _ = rules.daily(live, self.daily, now.date())
        checked = ledger.ms(now)
        # 整点（含跨日）前失效。按实际经过时间算，避免夏令时回拨后跳到下一轮整点。
        remaining = 3_600_000 - (now.minute * 60 + now.second) * 1000 - now.microsecond // 1000
        return {e["seq"] for e in entries}, dict(
            checked_ms=checked, valid_until_ms=checked + min(300_000, remaining),
            zone=getattr(now.tzinfo, "key", None) or now.strftime("UTC%z"), local_date=now.date().isoformat(),
            daily=daily, window=dict(start=window[0], end=window[1]), in_window=rules.within(window, now.hour))

    def __call__(self, e: dict, ban: dict) -> dict | None:
        current, summary = self.snapshot
        if e["seq"] not in current:
            return None
        active = ban["applicability"] == "active"
        rule = _limit(e)
        limit = active and rule is not None and rules.applies(e, rule, self.now.date())
        # 旧条款的星期只限制时窗或额度，不能把它套到另外的工具禁令上。
        return {**summary, "limit_today": limit, "today": limit or (active and bool(ban["deny"]))}


def ban_notice(error: str | None, effects: list[dict]) -> str | None:
    """仅陈述已核实的结果。未明确范围与仅保存原文不得显示为已生效。"""
    if error in {"ban_scope_required", "conflicting_ban", "invalid_ban"}:
        return "禁令缺少明确的执行范围或与已有约束冲突。本批操作未执行，原有禁令保持不变。"
    if any(x.get("enforcement") == "recorded" for x in effects):
        return "已保存禁令原文，尚不能自动强制执行。"
    return None


def told(e: dict) -> str:
    """把原话与可验证的执行状态一并展示给回答模型。"""
    state = enforcement(e)
    if state is None:
        return e["line"]
    if not policy(e):
        return f"{e['line']}（条款待核实，未自动执行）"
    label = {"enforced": "已有强制约束", "recorded": "只保存了原文，未自动执行", "clarify": "执行范围待澄清"}[state]
    return f"{e['line']}（他不许的，没写的例外都不算。{label}）"


def past(conn: Connection) -> list[dict]:
    """以前是这样、后来变了的「关于你」（ledger.was），先变的在前。"""
    return sorted((e for e in heads(conn, (FACT,)) if e["status"] == "replaced" and ledger.was(e)), key=lambda e: e["ended"])


def facts(conn: Connection) -> list[dict]:
    """回答他、替他办事时用的「关于你」：在用的，后面是以前的（past），那几句后面写着从什么时候到什么时候，不会当成现在的。"""
    return active(conn, (FACT,)) + [{**e, "line": f"{period.unmarked(e['line'])}（{ledger.was(e)}）"} for e in past(conn)]


# ───────────── 写 ─────────────

@contextmanager
def locked(pool: ConnectionPool) -> Iterator[Connection]:
    """拿着 MEMORY_LOCK（会话级，删除命令在另一个进程里也拿）做事，交出拿着锁的那个连接：里面的读写都用
    `with conn.transaction()`（锁一拿到就提交了，事务各管各的）。同一个进程里先排线程锁，免得等锁的线程各占一个连接。"""
    with _THREAD, pool.connection() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (MEMORY_LOCK,))
        conn.commit()
        try:
            yield conn
        finally:
            conn.rollback()
            conn.execute("SELECT pg_advisory_unlock(%s)", (MEMORY_LOCK,))
            conn.commit()


def new(kind: str, mid: str, line: str, section: str | None, vals: list[dict] | None, origin: dict,
        said_in: dict | None, cause: dict, t: int, model: str | None = None, prompt: str | None = None,
        rule: dict | None = None, hush: bool | None = None, seen: set[consent.Source] | None = None, moved_from: list[dict] | None = None, by: str | None = None, terms: dict | None = None) -> dict:
    """新的一条。seen：它出自哪里；不给的照 origin 算（consent.born）。by：说好了哪天让哪一条换掉的。"""
    return ledger.record(kind, mid, {
        "memory_id": mid, "line": line, "section": section, "values": vals, "rule": rule, "terms": terms, "hush": hush, "origin": origin,
        "privacy_version": sensitive.HUSH_VERSION if hush is not None else None,
        "said_in": said_in, "moved_from": moved_from or [], "seen": consent.pack(consent.born(origin) if seen is None else seen), "status": "active", "replaced_by": by,
        "removed_by": None, "cause": cause, "created_ms": t, "model": model, "prompt": prompt}, t)


def tighten(e: dict, hush: bool | None, values: list[dict] | None) -> dict:
    """重复输入只能增加遮蔽。尚未核验的值和隐私状态仍由原有审核流程处理。"""
    changes = {}
    if hush is True and e.get("hush") is not True:
        changes["hush"] = True
    if e.get("values") is not None and values:
        known = {(v["type"], v["value"]) for v in e["values"]}
        extra = [v for v in values if (v["type"], v["value"]) not in known]
        if extra:
            changes["values"] = [*e["values"], *extra]
    return changes


def version(e: dict, changes: dict, cause: dict, t: int, more: set[consent.Source] = frozenset()) -> dict:
    """这一条的下一版。又说了一遍的（changes 里换了 origin 的，或者给了 more：又说的那一处），出处加上这一处，以前的都留着；你改了字的，出处照旧，改成的那句以前有过的（Before）
    加上那一条的。"""
    p = {k: v for k, v in e.items() if k not in ("id", "kind", "seq", "changed_ms")}
    terms = e.get("terms") or {}
    if terms.get("watch") and cause.get("by") != "said" and (
            changes.get("line", e["line"]) != e["line"] or
            e["status"] != "active" and changes.get("status") == "active"):
        # File/App edits cannot silently extend a grant or fall back to the
        # unrestricted legacy checklist. The owner can re-register explicitly.
        changes = {**changes, "terms": {**terms, "watch": {**terms["watch"], "paused": True}}, "hush": True}
    if e.get("hush") is True:
        changes = {**changes, "hush": True}
    if cause.get("prompt") == sensitive.HUSH_VERSION and (changes.get("hush") is False or "heard" in changes):
        changes = {**changes, "privacy_version": sensitive.HUSH_VERSION}
    if changes.get("origin", {}).get("by") == "said":
        more = more | consent.born(changes["origin"])
    return ledger.record(e["kind"], e["id"], {**p, **changes, "seen": consent.pack(consent.told_in(e) | more), "cause": cause}, t)


def swapped(now: dict[str, dict], e: dict, by: str, cause: dict, t: int, ended: date | None, starts: date | None = None) -> list[dict]:
    """这一条被 by 那一条换掉了：要写的几版。now：每一条现在的样子（as_now，一批里前面写的 put 进去）。ended：哪天改掉的；None：他说记错了，从来不是这样。
    starts：换它的那一条那天才开始，到那天以前它照旧在用，后面写上到哪天。它自己还没开始就换了：从来没有过这样；说好了到时候让它换掉的那条，改由 by 来换。"""
    cause, own = {**cause, "entry": by}, period.spans(e["line"])[0]
    if own and own > period.today() and (starts is None or starts <= own):
        return [version(e, {"status": "replaced", "replaced_by": by, "ended": None}, cause, t),
                *(r for o in swapped_by(now, e) if o["status"] == "active" for r in swapped(now, o, by, cause, t, period.today(), starts))]
    if starts:
        return [version(e, {"line": period.mark(e["line"], own, starts), "replaced_by": by}, cause, t)]
    return [version(e, {"status": "replaced", "replaced_by": by, "ended": ended and ended.isoformat()}, cause, t)]


def back(e: dict, cause: dict, t: int, over: date | None = None, by: str | None = None) -> dict:
    """换掉过的（或者说好了哪天换掉的）一条回到在用的一版。over、by：还是说好了哪天让哪一条换掉的。"""
    return version(e, {"status": "active", "replaced_by": by, "ended": None, "line": period.mark(e["line"], period.spans(e["line"])[0], over)}, cause, t)


def freed(conn: Connection, now: dict[str, dict], e: dict, cause: dict, t: int, again: bool) -> list[dict]:
    """e 不算数了（撤销、去掉）：它说好了哪天换掉、那天还没到的几条，换掉了的（again）几条，回到没有它的样子。它自己说好了哪天让另一条换掉的，那几条到那天由另一条换；
    它是接着换的（周三改到周四，还没到日子又改到周五），原来换它们的那一条也跟着回来了：照旧到那天由那一条换。一写下来就说好了让 e 换掉的，没有更早的样子：照它自己。别的不再有到哪天。"""
    olds, out, over = [o for o in swapped_by(now, e) if again or o["status"] == "active"], [], period.spans(e["line"])[1]
    for o in olds:
        row = None if over and e["replaced_by"] else conn.execute(
            "SELECT payload FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND device_id = %s AND erased_by IS NULL"
            " AND payload->>'replaced_by' IS DISTINCT FROM %s ORDER BY t_captured DESC, seq DESC LIMIT 1", (SOURCE, o["kind"], o["id"], SERVER, e["id"])).fetchone()
        was = e if over and e["replaced_by"] else row and row["payload"]
        heir = was["replaced_by"] if was is e or was and was["replaced_by"] in {x["id"] for x in olds} else None
        out.append(back(o, {**cause, "entry": e["id"]}, t, period.spans(was["line"])[1] if heir else None, heir))
    return out


def as_now(conn: Connection, kinds=KINDS) -> dict[str, dict]:
    """编号 → 每一条现在的样子。"""
    return {e["id"]: e for e in heads(conn, kinds)}


def put(now: dict[str, dict], recs: list[dict]) -> list[dict]:
    """一批里先写的几版放进 now：同一批里后面的看着它们写，不看总账里旧的。"""
    now.update({r["ext_id"]: {**now[r["ext_id"]], **r["payload"]} for r in recs if r["ext_id"] in now})
    return recs


def swapped_by(now: dict[str, dict], e: dict) -> list[dict]:
    """e 换掉了的、说好了哪天换掉的（还在用）几条。"""
    return [o for o in now.values() if o["replaced_by"] == e["id"] and o["status"] in ("replaced", "active")]


def _chain(now: dict[str, dict], e: dict) -> list[dict]:
    """换掉 e 的那一条（说好了哪天换的也是），换掉那一条的……一直到最后。"""
    out = []
    while (e := now.get(e["replaced_by"])) is not None and e not in out:
        out.append(e)
    return out


def _heirs(conn: Connection, recs: list[dict]) -> list[dict]:
    """一批里新记的一条换掉了旧的一条：它是看着旧的那条写的，出自旧的那条自己和它的出处。以前的一条回到在用、换掉后来那条的，不是照后来那条写的，不算。"""
    old, top = {}, erase.ledger_top(conn)
    for r in recs:
        if r["kind"] in KINDS and r["payload"]["replaced_by"] and (e := head(conn, r["kind"], r["ext_id"])) is not None:
            old.setdefault(r["payload"]["replaced_by"], set()).update(consent.recalled([e], top))
    return [{**r, "payload": {**r["payload"], "seen": consent.pack(consent.told_in(r["payload"]) | old[r["ext_id"]])}}
            if r["kind"] in KINDS and r["ext_id"] in old and ((e := head(conn, r["kind"], r["ext_id"])) is None or e["status"] == "active") else r for r in recs]


def revised(conn: Connection, ids: Iterable[str]) -> dict[str, int]:
    """编号 → 最后一次变了的那一版（总账的编号）：记下、改、去掉、写回来、又说了一遍都算，后台填值（cause 是 fill）不算。"""
    return {r["ext_id"]: r["seq"] for r in conn.execute(
        "SELECT DISTINCT ON (ext_id) ext_id, seq FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = ANY(%s) AND device_id = %s AND erased_by IS NULL"
        " AND payload->'cause'->>'by' <> 'fill' ORDER BY ext_id, t_captured DESC, seq DESC", (SOURCE, list(KINDS), [*ids], SERVER))}


def wrote(conn: Connection, e: dict) -> int:
    """这一条现在这一句是什么时候写下的：新记的、改了字的、又说了一遍的、写回来的那一版。填值、挪到别的节、撤销了别的一条它跟着回来，都不算。"""
    at, line, status = 0, None, None
    for r in conn.execute("SELECT t_event, payload FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND device_id = %s"
                          " AND erased_by IS NULL ORDER BY t_captured, seq", (SOURCE, e["kind"], e["id"], SERVER)):
        p, by = r["payload"], r["payload"]["cause"]["by"]
        again = by == "said" and "entry" not in p["cause"] or by in ("file", "app") and status != "active"
        if p["status"] == "active" and (p["line"] != line or again):
            at = ledger.ms(r["t_event"])
        line, status = p["line"], p["status"]
    return at


def _one_each(conn: Connection, cause: dict, t: int) -> list[dict]:
    """在用的习惯里有几条管着同一样（填值时才认出来的、写回来的、撤销别的一条时跟着回来的）：留后写的那条（wrote，同一刻的比编号），
    它换得掉的（rules.over）标成被它换掉，各写一条决定（只写编号，不引那两句）。哪条先填完不算数。留的那条还没到日子（period.py）：那天才换。"""
    out, now = [], as_now(conn, (HABIT,))
    ways = [e for e in now.values() if e["status"] == "active" and e["rule"]]
    kinds = Counter(e["rule"]["kind"] for e in ways)
    ways = sorted((e for e in ways if kinds[e["rule"]["kind"]] > 1), key=lambda e: (wrote(conn, e), _num(e["id"])), reverse=True)
    for n, old in enumerate(ways):
        if banned(old):
            continue
        if (top := next((e for e in ways[:n] if rules.over(e, old)), None)) and old["replaced_by"] != top["id"]:
            starts = period.spans(top["line"])[0] if period.coming(top["line"]) else None
            out += [*put(now, swapped(now, old, top["id"], cause, t, period.today(), starts)), decisions.record(
                decisions.REMEMBER, f"习惯 {old['id']} 换成了 {top['id']}", decisions.HABIT, "这两条管着同一样：照后写的那条办",
                by=decisions.CODE, conversation_id=None, memory_id=old["id"], detail={"replaced": old["id"]}, t_ms=t,
                refs=[{"kind": HABIT, "id": top["id"]}, {"kind": HABIT, "id": old["id"]}])]
    return out


def _by_him(conn: Connection, e: dict) -> bool:
    """这一句他亲手在文件里、App 里写下过（添个标点、换个地方也算），或者答过“以后都这样吗”：照这一句读就行。只在对话里说过的，这一句是模型摘的，不是。"""
    return conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND device_id = %s AND erased_by IS NULL"
                        " AND payload->>'line' = %s AND (payload->'origin'->>'by' = 'learned' OR payload->>'status' = 'active'"
                        " AND payload->'cause'->>'by' IN ('file', 'app') AND payload->'cause'->>'entry' IS NULL) LIMIT 1",
                        (SOURCE, e["kind"], e["id"], SERVER, e["line"])).fetchone() is not None


class Ids:
    """发新编号：这一种用过的最大号往后数（拿着 MEMORY_LOCK 发，不会撞）。"""

    def __init__(self, conn: Connection):
        self.next = {k: max((_num(x) for x in ever(conn, k)), default=0) + 1 for k in KINDS}

    def __call__(self, kind: str) -> str:
        n = self.next[kind]
        self.next[kind] += 1
        return f"{PREFIX[kind]}{n}"


@contextmanager
def writing(conn: Connection) -> Iterator[None]:
    """读了总账再写的一个事务：一开头就拿收件的锁，读和写之间没有哪一条被彻底删了（收件时补删的不拿 MEMORY_LOCK，erase.rerun）。"""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        yield


def append(files: Files, conn: Connection, recs: list[dict]) -> list[int]:
    """一批写进总账（调用方在 conn.transaction() 里）。写下的一句（新的、改了字的、又说了一遍的）说到“发不发出去”：
    开着的授权在同一个事务里都停下来。填 values、记 hush 的那几版字没变，不算。
    写的里面有在用的规矩（rule）：后写的换掉管着同一样的（_one_each）。"""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
    seqs = ledger.append(conn, files.blobs, SERVER, _heirs(conn, recs), files.max_bytes) if recs else []
    ruled = [r["payload"] for r in recs if r["kind"] == HABIT and r["payload"]["status"] == "active" and r["payload"].get("rule")]
    if ruled and (more := _one_each(conn, ruled[-1]["cause"], ledger.now_ms())):
        seqs += ledger.append(conn, files.blobs, SERVER, more, files.max_bytes)
    # New hand-written lines already withhold candidate disclosures through
    # unseen(). Neither a stored value nor a generated copy is an instruction.
    return seqs


# ───────────── 两个文件 ─────────────

_BLOCK = re.compile(r"(?<!\s)\s*+(?<!#)\^([fh][0-9]+)(?![A-Za-z0-9-])")      # 编号，在行里哪儿都认。别的 ^ 是他的字；[[关于我#^f12]] 是链接
_HEADS = set(HEAD.values())
_ITEM = re.compile(r"^(?:(?:[-*+]|[0-9]+[.)])\s+|[-*+]$)")
_FRONT = re.compile(r"\A---[ \t]*\r?\n(?:.*\n)*?---[ \t]*(?:\r?\n|\Z)")
_HEADING = re.compile(r"#{1,6}(?:\s+(.*))?")      # 井号后面空一格才是标题；「#血压 上次 140」是一句话
_BREAKS = re.compile(r"(?<!\s)[^\S\n\r\v\f\x1c-\x1e\x85\u2028\u2029]*+[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]\s*+")        # 换行，连着两头的空白


def front(text: str) -> str:
    """文件最开头两行 --- 之间的（Obsidian 的文档属性），连那两行：不是记住的事，不读，重写时原样留在最前面。没有是空的。"""
    m = _FRONT.match(handfile.bare(text))
    return m[0] if m else ""


def _lines(text: str) -> list[str]:
    """要读的每一行：文档属性、版次以外的。"""
    return handfile.bare(text)[len(front(text)):].split("\n")


def _join(a: str, b: str, mark: str) -> str:
    """一条后面接上缩进的一行：他自己写了标点的照他的，没写的用 mark。"""
    return a + ("" if not a or a[-1] in "：，；、。！？" else " " if a[-1] in ":,;.!?" else mark) + b


def parse(text: str) -> list[tuple[str | None, str, str | None]]:
    """文件 → [(节，一句，编号)]。说明那一行（HEAD，一字不差的）、版次那一行、文档属性跳过；标题（_HEADING）是节名，还没写名字的不算；
    空行、只有列表记号的行、没编号又没有一个字的行（分隔线 ---、***、——）不算；别的每一行都是一条（去掉列表的记号和 ^编号，剩下的接起来；说明那一行被你改过也当成一条，不丢）。
    比上一条缩进两格以上的是它的小项，接到它后面，不另成一条：「妈妈叫王芳：生日 3 月 5 日；对花生过敏」。一条里有几个编号，照第一个。"""
    out, section, base, last = [], None, None, 0          # base：上一条缩进几格；last：上一行缩进几格
    for raw in _lines(text):
        s = raw.strip()
        if not s or s in _HEADS:
            continue
        if h := _HEADING.fullmatch(s):
            section, base = h[1] or section, None
            continue
        m, body = _BLOCK.search(s), _ITEM.sub("", _BLOCK.sub("", s).strip()).strip()
        mid, wide = m and m[1], raw.expandtabs(4)
        if not mid and not re.search(r"\w", body):
            body = ""
        pad = len(wide) - len(wide.lstrip(" "))
        if base is None or pad < base + 2:
            out.append((section, body, mid))
            base = pad
        elif body:
            sec, line, first = out[-1]
            out[-1] = sec, _join(line, body, "：" if pad > last else "；"), first or mid
        last = pad
    return [x for x in out if x[1]]


def headings(text: str) -> list[str]:
    """文件里有哪些标题。你新加的、下面还没写的，重写时留着（render）。"""
    return [h[1] for raw in _lines(text) if (h := _HEADING.fullmatch(raw.strip())) and h[1]]


def shown(line: str) -> str:
    """一句写进文件里的样子：一定是一行，里面没有版次、编号的写法。"""
    return _BREAKS.sub(" ", _BLOCK.sub("", handfile.MARK.sub("", line))).strip()


def sections(kind: str, entries: list[dict], more: list[str] = ()) -> list[tuple[str | None, list[dict]]]:
    """这一种在用的条目分好节，照文件里的先后：没分节的在最前面，固定的几节都有（空的也有），你自己加的节跟在后面。more：没有条目也要有的节。"""
    fixed = [*(SECTIONS if kind == FACT else ()), *more]
    groups: dict[str | None, list[dict]] = {}
    for e in entries:
        if e["kind"] == kind:
            groups.setdefault(e["section"], []).append(e)
    order = dict.fromkeys([None, *fixed, *groups])
    return [(s, groups.get(s, [])) for s in order if s in groups or s in fixed]


def render(kind: str, entries: list[dict], more: list[str] = (), top: str = "") -> str:
    """在用的条目 → 文件。关于你的固定几节、more 里的（文件里现有的标题）空的也写出来，好知道往哪儿加。top：文档属性（front）。"""
    out = [HEAD[kind], ""]
    for sec, items in sections(kind, entries, more):
        if sec is not None:
            out += [f"## {sec}", ""]
        out += [f"- {shown(e['line'])} ^{e['id']}" for e in items]
        if items:
            out.append("")
    return (top and top.rstrip("\n") + "\n") + "\n".join(out).rstrip("\n") + "\n"


@dataclass(frozen=True)
class Was:
    """他亲手写下的一句以前是哪几条（Before）。seen：出自哪里；moved_from：是哪几条的哪一版（有一字不差的，只算一字不差的）；
    origin、said_in：一字不差的那一条的，没有一字不差的（他改了字、新写的）是 None。"""
    seen: set[consent.Source]
    moved_from: list[dict]
    origin: dict | None = None
    said_in: dict | None = None
    hush: bool | None = None
    masks: list[dict] = field(default_factory=list)

    def masked(self, line: str, values: list[dict] | None) -> list[dict] | None:
        """Only carry values that still occur. A missing review must stay missing."""
        if values is None or not self.masks:
            return values
        return check_values([*(v for v in self.masks if _part(v["value"], line)), *values], line)

    def restrictions(self, entry: dict, line: str) -> dict:
        return tighten(entry, self.hush, self.masked(line, []))


class Before:
    """他亲手写下的一句，是不是两个文件里以前有过的哪一条（在用的、去掉的，每一版的字都算）：从一个文件剪到另一个的、去掉以后又写回来的。
    那句话不是他新想的，出处要跟着走，不然原来那一条不能发，挪一下就能发了；彻底删掉说它的那个对话，也不会漏了挪走的这一行。
    照字认（bare），或者照行尾带着的编号认。改了几个字、又没带编号的认不出，是他新写的。"""

    def __init__(self, conn: Connection):
        self.conn = conn

    @cached_property
    def now(self) -> dict[str, dict]:
        return {e["id"]: e for e in heads(self.conn)}

    @cached_property
    def history(self):
        """Temporary lookup inside the ledger transaction. Lineage is by the
        original file key. Only privacy and masks ignore the date suffix."""
        rows = self.conn.execute(
            "SELECT seq, ext_id, payload->>'line' AS line, payload->'origin' AS origin,"
            " payload->'said_in' AS said_in, payload->'hush' AS hush, payload->'heard' AS heard,"
            " payload->>'privacy_version' AS privacy_version, payload->'values' AS vals FROM records WHERE source_id = %s AND kind = ANY(%s)"
            " AND device_id = %s AND erased_by IS NULL ORDER BY t_captured, seq",
            (SOURCE, list(KINDS), SERVER)).fetchall()
        # A missing historical clearance blocks egress, but is not evidence that
        # the user explicitly prohibited edits or asked for a specific policy.
        state = consent.classified(rows, disclosure=False)
        out, first, masks, private = {}, {}, {}, set()
        for r in rows:
            at = first.setdefault(json.dumps(r["origin"], sort_keys=True), r["seq"])
            out.setdefault(bare(shown(r["line"])), {})[r["ext_id"]] = (r["origin"], r["said_in"], at, r["seq"])
            key = privacy_key(r["line"])
            if state[r["seq"]] is True:
                private.add(key)
            for v in r["vals"] or []:
                masks.setdefault(key, {})[v["type"], v["value"]] = v
        return out, masks, private

    def __call__(self, line: str, mid: str | None = None, but: str | None = None) -> Was:
        """line 以前是哪几条：出自对得上的每一条自己和它的出处；谁写的、在哪说的，接一字不差的那一条的，有几条就接最后说的（学来的也算；都是
        他亲手写的、改的，接最后写的）。都对不上，是他新写的，没有出处。mid：行尾带着的编号，那一条也算；它有彻底删了的字、
        这一句又不是还留着的哪一版：说不清。but：正在改的那一条，出处、从哪挪来的不算它自己；谁写的、在哪说的算。"""
        history, masks, private = self.history
        key = privacy_key(line)
        alike = history.get(bare(shown(line)), {})
        same = {i: x for i, x in alike.items() if i != but}
        there = {i: x[3] for i, x in same.items()}
        lost = mid is not None and mid not in there and self.conn.execute(
            "SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s AND erased_by IS NOT NULL UNION ALL"
            " SELECT 1 FROM tombstones WHERE source_id = %s AND kind = %s AND ext_id = %s LIMIT 1", (SOURCE, kind_of(mid), mid) * 2).fetchone() is not None
        there = {i: self.now[i]["seq"] for i in {mid} & self.now.keys()} | there
        origin, said_in, *_ = max(alike.values(), key=lambda x: (x[0]["by"] in ("said", "learned"), x[2]), default=(None, None))
        return Was(consent.recalled([self.now[i] for i in there], erase.ledger_top(self.conn)) | ({consent.UNCLEAR} if lost else set()),
                   [{"id": i, "seq": there[i]} for i in sorted(same or there)], origin, said_in,
                   True if key in private or any(self.now[i].get("hush") is True for i in there) else None,
                   list(masks.get(key, {}).values()))


# 一行变成记录，三样：改了字（换了节、写回来了）、没了、新的。读回文件和 App 那一页（edit、add）都走这里。
# before：这几个字以前是不是别的哪一条（Before），是的，出处、谁写的、在哪说的接过来。by：{by: file}，或 {by: app, device_id}——写成这一版的 cause，也写成更正记录的 where

def rewritten(conn: Connection, now: dict[str, dict], e: dict, line: str, section: str | None, by: dict, t: int, before: Before) -> list[dict]:
    """这一条现在写成 line、在 section 这一节：字改了写一版 edited（values 清空，等填；改成的一字不差是它以前的、别的哪一条的那句，接那一句的
    origin），节变了、以前不在用的（被换掉、去掉过）也写一版。它记下的改了字：一条更正；去掉过、撤销过又写回来：那一下的更正不再算数（撤销时跟着回来的那条不动，它自己也是文件里的
    一行）。什么都没变：不写。"""
    recs, changes, more = [], {}, set()
    if line != e["line"]:
        (start, over), (new_start, new_over) = period.spans(e["line"]), period.spans(line)
        if new_start != start:                       # 他改了从哪天起：说好了那天换掉的那条跟着改
            recs += [r for o in swapped_by(now, e) if o["status"] == "active"
                     for r in swapped(now, o, e["id"], by, t, period.today(), new_start if new_start and new_start > period.today() else None)]
        if over and not new_over:                    # 他把「不是了」那一截去掉了：不换了
            changes.update(replaced_by=None)
        if period.redated(e["line"], line):
            changes["line"] = line
        else:
            if e["status"] == "active" and enforcement(e) == "enforced":
                raise PolicyChange(e["id"])
            was = before(line, but=e["id"])
            more = was.seen
            changes.update(line=line, values=None, rule=None, terms=None, hush=was.hush, tries=0, origin=was.origin or {"by": "edited"},
                           said_in=was.said_in if was.origin else e["said_in"], moved_from=was.moved_from or e.get("moved_from", []))
        if e["status"] == "active" and (c := corrections.of_memory(conn, e, corrections.EDIT, line, by, t)):
            recs.append(c)
    if section != e["section"]:
        changes["section"] = section
    if e["status"] != "active":
        changes.update(status="active", replaced_by=None, removed_by=None, ended=None)
        recs += [ledger.record(CORRECTION, r["ext_id"], {**r["payload"], "status": "undone", "undone": {**by, "t_ms": t}}, t)
                 for r in corrections.dropping(conn, e["id"])]
    if changes and "values" not in changes:
        prior = before(line, but=e["id"])
        if stricter := prior.restrictions(e, line):
            changes.update(stricter)
            more.update(prior.seen)
    return recs + ([version(e, changes, by, t, more)] if changes else [])


def dropped(conn: Connection, now: dict[str, dict], e: dict, by: dict, t: int) -> list[dict]:
    """在用的这一条没了（文件里删了这一行、App 里点了“不用了”）：标成 removed。它记下的：一条更正。还没到日子的一条（period.py）：说好了那天换掉的那条，不换了。"""
    c = corrections.of_memory(conn, e, corrections.REMOVE, corrections.DROPPED[by["by"]], by, t)
    return [version(e, {"status": "removed", "removed_by": by["by"]}, by, t), *freed(conn, now, e, by, t, False), *([c] if c else [])]


def written(kind: str, mid: str, line: str, section: str | None, by: dict, t: int, was: Was) -> dict:
    """你亲手写的新的一条。was：这几个字以前是哪几条（Before）；一字不差的，谁写的、在哪说的接着它。"""
    return new(kind, mid, line, section, None, was.origin or {"by": "written"}, was.said_in, by, t, seen=was.seen, moved_from=was.moved_from, hush=was.hush)


# 读回：和他改的那一版比。文件末尾的版次说他是在哪一版上改的（handfile.py），memory_exports 里有那一版写了哪几条

KEPT = "30 days"                # 一版被后面的换下来多久以后清掉


def _d(s: str | None) -> str:
    """一句话、一个节名的摘要。"""
    return hashlib.sha256((s or "").encode()).hexdigest()[:32]


def _export(conn: Connection, kind: str, text: str) -> dict | None:
    """他是在哪一版上改的：memory_exports 里的那一行。文件没带版次（没存完整，或者他删了那一行）、带的认不出（清掉了的、几份拼在一起的）：
    None。同一版他存过几次的，底本是上次读到的那一份（_last）：一份一份接着改，改回去、写回来也认得出。"""
    marks = handfile.versions(text)
    return conn.execute("SELECT * FROM memory_exports WHERE kind = %s AND version = %s", (kind, *marks)).fetchone() if len(marks) == 1 else None


def _last(row: dict) -> dict[str, list[str]]:
    """带着这一版的文件，最后知道的样子（编号 → [那一行的摘要, 节的摘要]）：上次读到的；没读到过改动，就是写出去的。"""
    return row["lines"] if row["seen"] is None else row["seen"]


def _placed(conn: Connection, kind: str) -> dict | None:
    """最后写出去的那一版。"""
    return conn.execute("SELECT version, lines, front FROM memory_exports WHERE kind = %s AND placed ORDER BY version DESC LIMIT 1", (kind,)).fetchone()


def _uncut(conn: Connection, kind: str, text: str, now: list[dict]) -> str:
    """没存完整的文件（没有版次），去掉断开的那一截：整个是文档属性的前一截；或者末尾没有换行，最后一行是程序会写的某一行的前一截，
    那一行又不在文件里。"""
    before, _, last = text.rpartition("\n")
    if handfile.versions(text):
        return text
    if (put := _placed(conn, kind)) and put["front"].startswith(text):
        return ""
    if not last:
        return text
    whole, there = render(kind, now).split("\n"), before.split("\n")
    return before if last not in whole and any(x.startswith(last) and x not in there for x in whole) else text


def _history(conn: Connection, kind: str) -> dict[str, tuple[set[str], set[str]]]:
    """每一条在总账里有过的样子（摘要）。"""
    out: dict[str, tuple[set[str], set[str]]] = {}
    for r in conn.execute("SELECT ext_id, payload->>'line' AS line, payload->>'section' AS section FROM records WHERE source_id = %s"
                          " AND kind = %s AND device_id = %s AND erased_by IS NULL", (SOURCE, kind, SERVER)):
        lines, secs = out.setdefault(r["ext_id"], (set(), set()))
        lines.add(_d(shown(r["line"])))
        secs.add(_d(r["section"]))
    return out


def read_back(conn: Connection, kind: str, text: str, ids: Ids, t: int, ours: dict) -> tuple[list[dict], list[str]]:
    """读回一个文件（调用方在事务里）：返回（要写的版本，没收的几行的编号），并在同一个事务里记下这一份读到了什么（下次不会再读成新的改动）。
    和他改的那一版（_export）比：
    · 那一行没变：他没碰，总账现在是什么就是什么；变了：他改的，以他手改的为准（总账那边后来改的留在历史里），不在用的也回到在用；
      那一版里没有这一条、文件里有：他写回来的。节照样单独比。
    · 那一版里有、文件里没有：他删的；这一条后来又变过的，他删的是旧的那句，新的留着。写出去时还没有、上次读回才有的：另一个编辑器从同一版
      里加的，这一份里本来就没有，不算他删的，push 写回去。
    · 总账里在用、那一版里没有：程序后来加的，他还没见过，不动，下面 push 写出去。
    · 没编号、编号没见过、抄出来的：先照字找，是文件里没有的哪一条（编号删了、改错了；上次读回了没来得及写上编号）就是那一条；和别的行
      一字不差的不重复记；剩下的是他新写的。新写的这几个字，两个文件里以前有过的，是同一条，照接它的出处、谁写的、在哪说的（Before）。
    不知道是哪一版（可能没存完整，可能是开着的旧的一份）：只收他的字，少了的一律不算他删的，push 补回去。哪一行是他写的，照字认：这一条在
    总账里有过这句话的，是旧的，不算他改（不在用的也不回来）；从没有过的才是他改的。没编号的行，是哪一条在用的以前那句的，就是那一条。
    编号有彻底删掉的字的（整条删了，或者删了几版、那一版里也没有它了）：分不清这一行是不是删掉的那句，不收。这句话总账里没有、也不是
    程序删以前写的（ours，见 push），编号交给 push 去告诉他。"""
    have, used, by = as_now(conn, (kind,)), ever(conn, kind), {"by": "file"}
    items = parse(_uncut(conn, kind, text, [e for e in have.values() if e["status"] == "active"]))
    part = {r["ext_id"] for r in conn.execute("SELECT DISTINCT ext_id FROM records WHERE source_id = %s AND kind = %s"
                                              " AND erased_by IS NOT NULL", (SOURCE, kind))}
    row, there = _export(conn, kind, text), _history(conn, kind)
    had, past = (_last(row), {}) if row else ({}, there)

    def known(mid: str) -> tuple[set[str], set[str]] | None:
        """他改以前这一条是什么样；None：认不出。"""
        if mid in had:
            return {had[mid][0]}, {had[mid][1]}
        return None if mid in part else past.get(mid, (set(), set()))
    at: dict[str, int] = {}                                     # 编号 → 是第几行
    now = {i: shown(e["line"]) for i, e in have.items() if e["status"] == "active"}
    for n, (_, body, mid) in enumerate(items):                  # 编号和字都对得上
        if mid in have and mid not in at and (now.get(mid) == body or (k := known(mid)) is None or _d(body) in k[0]):
            at[mid] = n
    words: dict[str, list[str]] = {}
    for i, w in [*((i, had[i][0]) for i in have if i in had), *((i, _d(x)) for i, x in now.items()),
                 *((i, w) for i in now if i in past for w in past[i][0])]:
        words.setdefault(w, []).append(i)
    for n, (_, body, mid) in enumerate(items):                  # 照字找
        if n not in at.values() and (i := next((i for i in words.get(_d(body), ()) if i not in at), None)):
            at[i] = n
    for n, (_, body, mid) in enumerate(items):                  # 编号对得上，字是新的
        if n not in at.values() and mid in have and mid not in at:
            at[mid] = n
    # A file editor can strip the block ID while changing the date. Reattach only
    # an unambiguous match against the exact body from this export. Never guess
    # that an unmatched new line authorizes dropping a protected entry.
    guarded = {i for i in now if enforcement(have[i]) == "enforced"}
    unmatched = {n for n in range(len(items)) if n not in at.values()}
    for i in guarded - at.keys():
        if i not in had or _d(now[i]) != had[i][0]:
            continue
        matches = [n for n in unmatched if not items[n][2] and period.redated(now[i], items[n][1])]
        if len(matches) == 1 and sum(period.unmarked(now[i]) == period.unmarked(now[j]) for j in guarded - at.keys()) == 1:
            at[i] = matches[0]
            unmatched.remove(matches[0])
    recs, state, before, separate = [], {}, Before(conn), set()
    for mid in sorted(at, key=lambda i: (-len(_chain(have, have[i])), at[i])):          # 说好了哪天换掉的排在换它的那条前面：换它的那条改了哪天起，跟着改的是他刚改过的字
        section, body, _ = items[n := at[mid]]
        e, k = have[mid], known(mid)
        if k is None:
            continue
        state[mid] = [_d(body), _d(section)]
        mine, moved = _d(body) not in k[0], _d(section) not in k[1]
        if e["status"] == "active":
            line = body if mine and body != now[mid] else e["line"]
            if mid in guarded and line != e["line"] and not period.redated(e["line"], line):
                # Publish both lines. The new text goes through normal import and
                # inherits privacy, never the original policy's authority.
                separate.add(n)
                del state[mid]
                continue
            recs += put(have, rewritten(conn, have, e, line, section if moved else e["section"], by, t, before))
            now[mid] = shown(line)
        elif mine:
            recs += put(have, rewritten(conn, have, e, body if body != shown(e["line"]) else e["line"], section, by, t, before))
            now[mid] = body
    for mid in sorted(had.keys() - at.keys(), key=_num):        # 只有知道是哪一版的才走得到这里
        if mid in guarded and (unmatched or any(i == mid for _, _, i in items)):
            continue
        if mid in row["lines"] and mid in now and _d(now[mid]) == had[mid][0]:
            recs += put(have, dropped(conn, have, have[mid], by, t))
            del now[mid]
    rows, untaken = {n for mid, n in at.items() if known(mid) is not None} - separate, []
    same = {items[n][1] for n in rows} | set(now.values())
    for n, (section, body, mid) in enumerate(items):
        if n in rows or body in same:
            continue
        if mid in used and (mid not in have or known(mid) is None):
            untaken += [] if _d(body) in there.get(mid, ((),))[0] or _d(body) == ours.get(mid, [None])[0] else [mid]
            continue
        if mid in have and _d(body) in known(mid)[0]:
            continue                                            # 同一条的旧的一行（新的一份后面贴了旧的一份）
        new_id = ids(kind)
        recs.append(written(kind, new_id, body, section, by, t, before(body, mid)))
        state[new_id] = [_d(body), _d(section)]
        same.add(body)
    if row and (state, True) != (_last(row), row["placed"]):    # 这一版的文件读到了什么
        conn.execute("UPDATE memory_exports SET seen = %s, placed = true WHERE kind = %s AND version = %s", (Jsonb(state), kind, row["version"]))
    if row and front(text) != row["front"]:
        conn.execute("UPDATE memory_exports SET front = %s WHERE kind = %s AND version = %s", (front(text), kind, row["version"]))
    return recs, untaken


def pull(files: Files, conn: Connection, ours: dict[str, dict] = {}) -> tuple[dict[str, str | None], dict[str, list[str]]]:
    """读回两个文件（拿着锁），返回（读到的全文，没收的几行的编号）；文件不在：不读，是 None。写总账和记下读到了什么在同一个事务里：后面的事
    没做成、文件没重写，下次也不会把同一处再读一遍。没收的那几行这时还在文件里，push 换文件时才没有，由它告诉他。
    不是文字的那个文件（handfile.Unreadable）：入口不读它，返回里也没有它，push 就不去盖它；
    说给用户听，等他改好（带着原来的版次，照样读得回），另一个文件、App 那一页照常。不能说给他听的（删除命令、8090）：报错，不往下做。"""
    texts = {}
    for kind in KINDS:
        path = files.path(kind)
        try:
            texts[kind] = handfile.read(path) if path.exists() else None
        except handfile.Unreadable as e:
            if files.tell is None:
                raise
            files.tell(f"memory_unreadable:{TYPE[kind]}", f"{e}。里面的改动我读不到，也没去动它：改好再存一次就行")
    return texts, _take(files, conn, texts, ours)


def _take(files: Files, conn: Connection, texts: dict[str, str | None], ours: dict[str, dict] = {}) -> dict[str, list[str]]:
    """读到的两个文件的全文记进总账（拿着锁），返回没收的几行的编号。"""
    t = ledger.now_ms()
    with writing(conn):
        ids = Ids(conn)
        got = {kind: read_back(conn, kind, text, ids, t, ours.get(kind, {})) for kind, text in texts.items() if text is not None}
        append(files, conn, [r for recs, _ in got.values() for r in recs])
    return {kind: untaken for kind, (_, untaken) in got.items()}


def unread(files: Files) -> list[str]:
    """往外发以前读回两个文件，返回没读成的那几个的名字（consent.waiting）：里面可能刚写了别往外发。不管什么原因：不是文字、没有权限、
    写出去过的文件不在了；读到了却记不进总账的，两个都算。有几行没收的（read_back）也算：里面写了什么不在总账里，说没说别往外发认不了；
    这里不换文件、不告诉他，等下一次重写（push：每一轮开头、每次心跳）把那几行去掉、说给他听，就不挡了。原因写进日志，什么都不抛。"""
    texts, bad = {}, []
    try:
        with locked(files.pool) as conn:
            with conn.transaction():
                placed = {r["kind"] for r in conn.execute("SELECT DISTINCT kind FROM memory_exports WHERE placed")}
            for kind in KINDS:
                try:
                    texts[kind] = handfile.read(files.path(kind))
                except FileNotFoundError:
                    if kind in placed:
                        bad.append(kind)
                except (OSError, handfile.Unreadable) as e:
                    log.warning("%s 没读成：%s", files.path(kind).name, where(e))
                    bad.append(kind)
            bad += [kind for kind, untaken in _take(files, conn, texts).items() if untaken]
    except Exception as e:  # noqa: BLE001 —— 没读回就不能照开着的授权发，这一轮照常在本机答
        log.error("读回记忆的两个文件：%s", where(e))
        bad = KINDS
    return [files.path(kind).name for kind in bad]


def ours(conn: Connection) -> dict[str, dict]:
    """两个文件里程序写的每个编号是哪一行（摘要）。刚 push 完、要彻底删以前取，删完那一次 push 用。"""
    with conn.transaction():
        return {kind: r["lines"] for kind in KINDS if (r := _placed(conn, kind))}


def push(files: Files, conn: Connection, ours: dict[str, dict] = {}) -> None:
    """照总账重写两个文件（拿着锁）。先读回；换文件之前发现他又存过盘，再读回、再来。没收的几行、补回去的几行，说给用户听。
    ours：彻底删以前程序写的那几行，删完第一次重写时给：还是它，就不是他写的，不用说。"""
    while True:
        texts, untaken = pull(files, conn, ours)
        with conn.transaction():
            now = active(conn)
        if all([_place(files, conn, kind, text, now, untaken.get(kind, [])) for kind, text in texts.items()]):
            break
    if files.tell is None:
        return                                                  # 8090、删除命令没收的、补回去的：记在表里，入口下次说
    with conn.transaction():
        rows = conn.execute("SELECT kind, sum(restored) AS n FROM memory_exports WHERE placed AND restored > 0 GROUP BY kind ORDER BY kind").fetchall()
        lost = conn.execute("SELECT kind, version, untaken FROM memory_exports WHERE placed AND untaken <> '[]' ORDER BY kind, version").fetchall()
    for r in lost:
        mids = list(dict.fromkeys(r["untaken"]))
        files.tell(f"memory_untaken:{TYPE[r['kind']]}:{r['version']}",          # 一版一个 key：入口同一个 key 一天只说一次
                   f"{files.path(r['kind']).name} 里编号 {'、'.join(mids)} 的 {len(r['untaken'])} 行我没收：这个编号有彻底删掉的字，分不清你写的"
                   f"是不是删掉的那句。想留就去掉行尾的编号（{'、'.join('^' + m for m in mids)}）再写一遍")
        with conn.transaction():
            conn.execute("UPDATE memory_exports SET untaken = '[]' WHERE kind = %s AND version = %s", (r["kind"], r["version"]))
    for r in rows:
        files.tell(f"memory_restored:{TYPE[r['kind']]}", f"{files.path(r['kind']).name} 末尾没有我写的“第 N 版”那一行，可能没存完整："
                   f"上次有、这次没有的 {r['n']} 条我补回去了，真不要的再删一次")
        with conn.transaction():
            conn.execute("UPDATE memory_exports SET restored = 0 WHERE kind = %s AND placed", (r["kind"],))


def publish(files: Files, conn: Connection) -> None:
    """要记的已经提交进总账了，照它重写两个文件（拿着锁）。写不成：那件事还是记成了，不当成没做成；另外告诉他文件没写成（files.failed），
    总账里的下次读回、重写时补上。"""
    try:
        push(files, conn)
    except OSError as e:
        if files.failed is None:
            raise
        files.failed(e)


def _place(files: Files, conn: Connection, kind: str, seen: str | None, now: list[dict], untaken: list[str]) -> bool:
    """写出去一版：先把这一版里有什么提交进表，再换文件，再记上换好了。和文件一样、版次也是最后那一版：不写，不涨版次；那一版里有一条删过
    几版（forget 去掉了它的摘要）、它还在文件里的，另写一版，不然他在那一行上改的认不出。seen：读到的
    全文，没有这个文件是 None。untaken：里面没收的几行的编号。他又存过盘：返回 False。"""
    with conn.transaction():
        last, text = _placed(conn, kind), _uncut(conn, kind, seen or "", now)
        # 文档属性只在文件里有：带着版次的（存完整了的）照它的，别的里没有就用上次的
        top = front(text) or ("" if last is None or handfile.versions(text) else last["front"])
        body = render(kind, now, headings(text), top)
        lines = {mid: [_d(line), _d(section)] for section, line, mid in parse(body)}
        if seen is not None and last and (handfile.bare(seen).rstrip(), handfile.versions(seen), last["lines"]) == (body.rstrip(), {last["version"]}, lines):
            return True
        # 认不出是哪一版的文件里少了的（上次写出去过、现在还在用）：补回去几条
        there = {mid for _, _, mid in parse(seen or "")} | {b for _, b, _ in parse(seen or "")}
        lost = 0 if seen is None or last is None or _export(conn, kind, seen) else sum(
            e["kind"] == kind and e["id"] in last["lines"] and e["id"] not in there and shown(e["line"]) not in there for e in now)
        version = conn.execute("SELECT coalesce(max(version), 0) + 1 AS v FROM memory_exports WHERE kind = %s", (kind,)).fetchone()["v"]
        conn.execute("INSERT INTO memory_exports (kind, version, lines, restored, untaken, front) VALUES (%s, %s, %s, %s, %s, %s)",
                     (kind, version, Jsonb(lines), lost, Jsonb(untaken), top))
        conn.execute("DELETE FROM memory_exports a WHERE a.kind = %s AND EXISTS (SELECT 1 FROM memory_exports b WHERE b.kind = a.kind"
                     " AND b.version > a.version AND b.placed AND b.made_at < now() - %s::interval) AND a.untaken = '[]'", (kind, KEPT))
    if not handfile.swap(files.path(kind), seen, f"{body}\n{handfile.mark(version)}\n"):
        return False
    with conn.transaction():
        conn.execute("UPDATE memory_exports SET placed = true WHERE kind = %s AND version = %s", (kind, version))
    return True


def forget(cur: Cursor, erased: list[tuple[str, str]]) -> None:
    """彻底删了的那几条（种类，编号）：各版里它们的编号和摘要也删掉（erase.py 的写入事务里调）。"""
    cur.executemany("UPDATE memory_exports SET lines = lines - %s::text, seen = seen - %s::text WHERE kind = %s",
                    [(mid, mid, kind) for kind, mid in erased])


def sync(files: Files) -> None:
    """读回、重写。每一轮用记忆以前、每次心跳调。"""
    with locked(files.pool) as conn:
        push(files, conn)


# ───────────── 有没有别往外说的意思 ─────────────

def hushed(ask: Callable[[], bool]) -> bool:
    """Invalid privacy decisions must never clear a line for sharing."""
    try:
        return ask()
    except (BadAnswer, ContextLimit) as e:
        log.warning("记住的一条，认它有没有别往外说的意思：%s", where(e))
        return True


def heed(files: Files, assistant) -> None:
    """还没看过的句子，一句一句看（hushed）。现在的一句记在这一条的 hush 上；在用、有的：开着的授权都停下来，写它以后他又亲手改过的不动。
    改掉了的、去掉了的也看：照着它写的提醒、答的几轮还在，没看过就一直发不出去（consent.written）。改掉了的记在 heard 上。
    连不上就抛出去（没看过的照旧不发）；别的都问得成、只有问这一句才出错的（asking）当有，不挡着别的。
    问的时候不拿着锁；问完拿着锁再看，还没人记过就写（这一会儿填上了 values 不要紧）。"""
    from ..inference import asking

    with files.pool.connection() as conn:
        todo = {(e["kind"], e["id"], e["line"]): e["seq"] for e in active(conn) if e.get("hush") is None}
        old = {(*k, line): seq for k, vs in consent.written(conn).items() for seq, line, said in vs if said is None}
    for (kind, mid, line), seq in {**todo, **old}.items():
        used = {"model": assistant.name}
        source, failure = inputs.read(line), None
        try:
            decision = (asking(assistant, lambda: sensitive.assess(assistant, source.user, used=used), TRIES)
                        if source.user.strip() else Privacy(source=1, action="local", target="source", topics=[]))
        except (BadAnswer, ContextLimit):
            decision = Privacy.unresolved()
        except NotPermitted:                 # 没问：照旧是没看过的，开着的授权都不算数
            raise
        except ModelUnavailable as error:
            failure, decision = error, Privacy.unresolved()
        says = decision.private or bool(source.references)
        with locked(files.pool) as conn, writing(conn):
            now = head(conn, kind, mid)
            if now is None or now["line"] == line and now.get("hush") is not None:
                continue
            if (decision.target == "cloud" and (now["line"], now["status"]) == (line, "active")
                    and (now["origin"].get("by") in ("written", "edited") or now["origin"].get("edited") is True)
                    and not now.get("said_in")):
                consent.pause(conn, files.blobs, files.max_bytes, {"by": "line", "memory_id": mid}, wrote(conn, now),
                              topics=decision.topics, review=decision.action == "review")
            if not failure:
                found = {"hush": says} if now["line"] == line else {"heard": {**(now.get("heard") or {}), str(seq): says}}
                append(files, conn, [version(now, found, {"by": "fill", "model": used["model"], "prompt": sensitive.HUSH_VERSION}, ledger.now_ms())])
        if failure:
            # Commit the hold, leaving the source pending for the next local attempt.
            raise failure


# ───────────── 填 values（你亲手写、亲手改的）─────────────

TRIES = 3
FILL_VERSION = "fill-3"
VALUE_SCHEMA = {"type": "array", "items": schema(value={"type": "string"}, type={"type": "string", "enum": list(VALUE_TYPES)}, who={"type": ["string", "null"]})}
FILL_SCHEMA = schema(lines={"type": "array", "items": schema(id={"type": "string"}, values=VALUE_SCHEMA)})
# 习惯：顺带认它是不是在定程序的那几样（rules.py）
FILL_HABITS_VERSION = "fill-habits-8"
FILL_HABITS_SCHEMA = schema(lines={"type": "array", "items": schema(id={"type": "string"}, values=VALUE_SCHEMA,
                                                                    rule=rules.SCHEMA, terms=standing.SCHEMA)})


def _flat(text: str) -> tuple[str, list[int]]:
    """规范化过的文字，每个字在原文里的位置。"""
    out = [(c, i) for i, ch in enumerate(text) for c in normalize(ch)]
    return "".join(c for c, _ in out), [i for _, i in out]


def _part(value: str, line: str) -> str | None:
    """这个值在这一句里是哪一段，照这一句的写法：先照原样找（全角、半角算一样），再不算空白和标点找（「林小满」是「林 小满」）。
    没有，或者只是一个英文词、一个数里的一截（「Lily」里的 Li，换代号时也不会在那儿换）：None。"""
    def splits(i: int) -> bool:
        two = normalize(line[i - 1:i + 1]) if 0 < i < len(line) else "，"
        return two.isdigit() or two.isascii() and two.isalpha()
    for plain in (_flat, fold):
        want, (there, at) = plain(value)[0], plain(line)
        for m in re.finditer(re.escape(want), there) if want else ():
            a, b = at[m.start()], at[m.end() - 1] + 1
            if not splits(a) and not splits(b):
                return line[a:b]
    return None


def submitted_values(values, line: str):
    """A caller-provided mask is part of the write contract, never optional once provided."""
    if values is None:
        return None
    result = []
    for i, v in enumerate(values):
        checked = check_values([v.model_dump()], line)
        if not checked or checked[0]["value"] != v.value:
            raise Conflict("invalid_private_value", field=["values", i, "value"], reason="literal_span_required")
        if v.who is not None and checked[0].get("who") != v.who:
            raise Conflict("invalid_private_value", field=["values", i, "who"], reason="person_span_required")
        if any(x["type"] == v.type and x["value"] == v.value for x in result):
            raise Conflict("invalid_private_value", field=["values", i], reason="duplicate")
        result.extend(checked)
    return result


def check_values(raw, line: str) -> list[dict] | None:
    """模型给的 values：每个要是 {value, type, who}，type 在 VALUE_TYPES 里；value 记成这一句里的那一段（_part），换代号照它的写法。who 只有人名的才留，这一句里没有那个称呼的当没说。
    写法不对、列的值这一句里没有（里面有要换的，程序找不到是哪几个字）：None，这一条没填好。"""
    if not (isinstance(raw, list) and all(isinstance(v, dict) and isinstance(v.get("value"), str)
                                          and v.get("type") in VALUE_TYPES for v in raw)):
        return None
    got = [(_part(v["value"].strip(), line), v["type"], v.get("who")) for v in raw if v["value"].strip()]
    if any(s is None for s, *_ in got):
        return None
    whose = {s: w for s, k, w in got if k == people.PERSON and isinstance(w, str) and w.strip() and _part(w.strip(), line)}
    return [{"value": s, "type": k, **({"who": whose.get(s)} if k == people.PERSON else {})} for s, k in dict.fromkeys((s, k) for s, k, _ in got)]


def fill(files: Files, assistant) -> list[tuple[dict, str]]:
    """先检查隐私。填值时一次返回手写习惯的条款和规则，原有结构化决定不再判定。
    对失败条目独立重试，达到上限后保留原文、禁止把未脱敏资料送往云端。"""
    with _FILLING:
        heed(files, assistant)
        with files.pool.connection() as conn:
            todo = [e for e in heads(conn) if filling(e) or unrelated(e)]
        gave_up = []
        for kind in KINDS:
            mine = [e for e in todo if e["kind"] == kind]
            for batch in ([e for e in mine if not e.get("tries")], *([e] for e in mine if e.get("tries"))):
                if batch:
                    gave_up += _fill(files, assistant, kind, {e["id"]: e for e in batch})
        return [(e, f"记住的「{e['line']}」未能完成结构化校验，已试 {TRIES} 次。这一条不发给云端，别的照常。改一下这一句会重新看。") for e in gave_up]


def _fill(files: Files, assistant, kind: str, mine: dict[str, dict]) -> list[dict]:
    """问一次（mine：编号 → 条目），填上的、没填上的都写一版。返回不再填的。"""
    from ..inference import asking

    task, version_, sch = (("fill", FILL_VERSION, FILL_SCHEMA) if kind == FACT
                           else ("fill:habits", FILL_HABITS_VERSION, FILL_HABITS_SCHEMA))
    model = assistant.name
    try:
        data = dict(title="关于我" if kind == FACT else "我的习惯", lines="\n".join(f"{i}：{undated(e['line'])}" for i, e in mine.items()),
                    types="、".join(VALUE_TYPES))
        ans, usage = asking(assistant, lambda: assistant.read(task, data, sch))
        model = usage["model"]
        if not isinstance(got := ans.get("lines"), list):
            raise BadAnswer("填 values 的回答不对", json.dumps(ans, ensure_ascii=False))
    except (BadAnswer, ContextLimit) as e:
        log.warning("填 values 没成：%s", where(e))
        got = []
    answers = [x for x in got if isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"] in mine]
    counts = Counter(x["id"] for x in answers)
    said = {x["id"]: x for x in answers if counts[x["id"]] == 1}
    recs, gave_up, cause = [], [], {"by": "fill", "model": model, "prompt": version_}
    with locked(files.pool) as conn:
        pull(files, conn)                            # 问模型这一会儿他在文件里改的先读回，再认没变过
        t = ledger.now_ms()
        with writing(conn):
            ruled, before = {}, Before(conn)
            for mid, e in mine.items():
                now, x = head(conn, kind, mid), said.get(mid, {})
                if not now or now["seq"] != e["seq"]:
                    continue
                vals = check_values(x.get("values"), e["line"])
                rule, terms = e["rule"], e.get("terms")
                if vals is not None and kind == HABIT and not (rule or terms) and _by_him(conn, e):
                    try:
                        # 只有新版手写条目的首次填值可归类。缺字段旧版和已填值旧版必须由本人核实。
                        if "terms" not in e or e["values"] is not None:
                            raise ValueError("unverified_legacy")
                        terms, rule = standing.check(x, e["line"])
                    except ValueError as error:
                        log.warning("习惯校验失败：%s", error)
                        vals = None
                if vals is None:
                    n = e.get("tries", 0) + 1
                    recs.append(version(e, {"tries": n}, cause, t))
                    gave_up += [e] if n >= TRIES and e["values"] is None else []
                    continue
                if e["values"] is not None:              # 名字早填过了，只补是他的谁
                    whose = {v["value"]: v["who"] for v in vals if v["type"] == people.PERSON}
                    vals = [{**v, "who": whose.get(v["value"])} if v["type"] == people.PERSON else v for v in e["values"]]
                prior = before(e["line"], but=mid)
                recs.append(version(e, {"values": prior.masked(e["line"], vals), "rule": rule, "terms": terms,
                                        "hush": prior.hush or e.get("hush")}, cause, t))
                if rule and not e["rule"]:
                    ruled[mid] = rule
            append(files, conn, recs)
            append(files, conn, [decisions.ruled(mine[e["id"]], ruled[e["id"]], model=model, prompt=version_, t_ms=t)
                                 for e in habits(conn) if e["id"] in ruled])
        publish(files, conn)
    return gave_up


# ───────────── App 里的「记住的事」那一页 ─────────────

class NotFound(Exception):
    pass


class Gone(Exception):
    """彻底删了：按编号删的（拒收名单里有它），或跟着对话、那几轮删的（行留着编号）。"""


class Duplicate(Exception):
    """改成了和别的一条在用的一字不差。"""


class PolicyChange(Exception):
    """A body rewrite is not an explicit revocation of a live policy."""


class Changed(Exception):
    """他在 App 里看到的那一句已经不是现在的这一句。entry：现在的那一条，给他再看一眼。"""

    def __init__(self, e: dict):
        super().__init__(e["id"])
        self.entry = e


def find(conn: Connection, mid: str) -> dict:
    """编号 → 它的当前版本。彻底删了：Gone；没有：NotFound。"""
    kind = kind_of(mid)
    e = head(conn, kind, mid) if kind else None
    if e is None:
        raise (Gone if kind and mid in ever(conn, kind) else NotFound)(mid)
    return e


def listing(files: Files) -> list[dict]:
    """在用的每一条，照两个文件里的先后，后面是以前的（past）；先读回文件里的改动。"""
    with locked(files.pool) as conn:
        pull(files, conn)
        publish(files, conn)
        with conn.transaction():
            entries = heads(conn)
            now = [e for e in entries if e["status"] == "active"]
            gone = past(conn) + [e for e in entries if e["status"] != "active" and policy(e)]
    return [e for kind in KINDS for _, items in sections(kind, now) for e in items] + gone


def edit(files: Files, mid: str, line: str | None, by: dict, seen: str) -> dict:
    """在 App 里改一条，等于在文件里改这一行（不在用的：把这一行写回去，回到在用）；line 是 None：等于删这一行，
    以前的（past）从那几条里去掉（写回来还是以前的），别的不在用的原样返回。以前的一条写回来（「又是这样了」）：回到在用，换掉它的那一条改成以前的。by：{by: app, device_id}。seen：他看到的那一句；和现在的不一样（文件里、对话里刚改过）：不写，抛 Changed。
    已经是要改成的样子（同一下来了两次）：照旧算成。返回它现在的样子。"""
    def recs(conn: Connection, t: int) -> tuple[str, list[dict]]:
        e = find(conn, mid)
        gone = e["status"] != "active" and ledger.was(e)
        if line is None and e["status"] != "active":
            return mid, [version(e, {"status": "removed", "removed_by": by["by"]}, by, t)] if gone and e["status"] == "replaced" else []
        if gone and e["status"] == "removed" and line == e["line"] == seen:          # 从以前的里去掉了又撤回：还是以前的
            return mid, [version(e, {"status": "replaced", "removed_by": None}, by, t)]
        if seen != e["line"] and line != e["line"]:
            raise Changed(e)
        if line is None:
            return mid, dropped(conn, as_now(conn), e, by, t)
        if any(o["line"] == line and o["id"] != mid for o in active(conn, (e["kind"],))):
            raise Duplicate(mid)
        if gone and e["status"] == "replaced" and line == e["line"] == seen:         # 又是这样了：换掉它的那一条（又换过的，最后那一条）从今天起不是了
            now = as_now(conn)
            if (last := next((x for x in _chain(now, e) if x["status"] == "active"), None)) is None:
                return mid, [back(e, by, t)]
            over = period.spans(last["line"])[1]                                     # 那一条说好了哪天让另一条换掉的：到那天照换
            return mid, [back(e, by, t, over, over and last["replaced_by"]), *swapped(now, last, mid, by, t, period.today())]
        return mid, rewritten(conn, as_now(conn), e, line, e["section"], by, t, Before(conn))
    return _by_hand(files, by, recs)


def add(files: Files, kind: str, line: str, by: dict) -> dict:
    """在 App 里加一条，等于在文件里加一行（关于你的加在「其他」那一节）。在用的里有一字不差的：不重复记，返回那一条。"""
    def recs(conn: Connection, t: int) -> tuple[str, list[dict]]:
        twin = next((e for e in active(conn, (kind,)) if e["line"] == line), None)
        if twin:
            prior = Before(conn)(line, but=twin["id"])
            changes = prior.restrictions(twin, line)
            return twin["id"], [version(twin, changes, by, t, prior.seen)] if changes else []
        mid = Ids(conn)(kind)
        return mid, [written(kind, mid, line, REST if kind == FACT else None, by, t, Before(conn)(line))]
    return _by_hand(files, by, recs)


def _by_hand(files: Files, by: dict, recs: Callable[[Connection, int], tuple[str, list[dict]]]) -> dict:
    """先读回文件，再写 recs(conn, t) 给的（编号，要写的），再重写文件。返回那一条现在的样子。"""
    with locked(files.pool) as conn:
        pull(files, conn)
        with writing(conn):
            authority.device(conn, by.get("device_id"))
            mid, out = recs(conn, ledger.now_ms())
            if out:
                previous = head(conn, kind_of(mid), mid)
                # Direct owner edits to the policy itself remain available, including revocation.
                if not previous or not policy(previous):
                    item = next(x["payload"] for x in out if x["ext_id"] == mid)
                    authority.require(conn, "forget" if item["status"] == "removed" else "remember")
            append(files, conn, out)
            e = head(conn, kind_of(mid), mid)
        publish(files, conn)
    return e


# ───────────── 撤销（App 里“记下了”旁边那个按钮）─────────────

def withdrawn(conn: Connection, now: dict[str, dict], e: dict, cause: dict, where: dict, t: int, reason: str | None = None,
              more: set[consent.Source] = frozenset(), again: bool = True) -> tuple[list[dict], dict | None]:
    """撤销在用的一条要写的几版和更正记录（没有的 None），参数同 undo。now：每一条现在的样子（as_now）。"""
    old = freed(conn, now, e, cause, t, again)
    c = corrections.of_memory(conn, e, corrections.UNDO, "撤销了", where, t, {"reactivated": [r["ext_id"] for r in old]}, reason)
    return [version(e, {"status": "removed", "removed_by": "undo"}, cause, t, more), *old, *([c] if c else [])], c


def undo(files: Files, mid: str, cause: dict, where: dict, reason: str | None = None,
         check=None, seen: str | None = None, more: set[consent.Source] = frozenset(), again: bool = True) -> tuple[dict, dict | None]:
    """撤销一条：标成 removed（undo），不是彻底删除。它换掉过的那几条回到在用（again，这一句等于没说过）；对话里说不要了的，不回来。已经不在用的原样返回。
    cause：App 里点的 {by: undo, device_id}，对话里说的 {by: said, 对话、轮次、那句话}；where：更正记录里写在哪改的。
    check(conn)：写以前（拿着收件的锁）再认一遍，它自己抛错（对话里说的：那个对话这时被删了，抛 gateway.Erased）。
    seen：App 里点的，他看到的那一句，和现在的不一样：不写，抛 Changed（同 edit）。对话里说的没有这一样（本机模型刚从现在的几条里认的）。more：原因是本机模型摘的，里面有哪几样的字（correct.Fix._beside），这一条的出处加上它们。
    返回（这一条的当前版本，写的更正记录；它不是你说的、学来的，或者已经不在用：None）。"""
    kind = kind_of(mid)
    with locked(files.pool) as conn:
        pull(files, conn)
        with writing(conn):
            authority.device(conn, where.get("device_id"))
            e = find(conn, mid)
            if e["status"] != "active":
                return e, None
            if seen not in (None, e["line"]):
                raise Changed(e)
            if not policy(e):
                authority.require(conn, "forget")
            t = ledger.now_ms()
            recs, c = withdrawn(conn, as_now(conn), e, cause, where, t, reason, more, again)
            if check is not None:
                check(conn)
            append(files, conn, recs)
            e = head(conn, kind, mid)
        publish(files, conn)
    return e, c and c["payload"]


# ───────────── 给 App、给本机的工具 ─────────────

def local_objs(conn: Connection, entries: list[dict]) -> list[dict]:
    """本机的只读工具（mcp_server.py）看到的几条：真名，不换代号。may_tell_outside：这一条的内容能不能说给外面的人、外面的模型：
    他自己说过别往外说的、出自他说过别往外说的地方的、出自一轮有没开着的私事的、还没看过的都不能（和一轮发云端用的是同一套，
    for_turn、consent.carried）。"""
    ready, grants = {e["id"] for xs in for_turn(conn) for e in xs}, consent.sendable(conn, [])
    held = consent.carried(conn, {e["id"]: consent.told_in(e) for e in entries})
    return [{**_local_obj(e), "may_tell_outside": e["id"] in ready and not consent.shut(held[e["id"]], grants)} for e in entries]


def _local_obj(e: dict) -> dict:
    return {"id": e["id"], "line": e["line"], **({"section": e["section"]} if e["kind"] == FACT else {}),
            **({"rule": rules.managed(e.get("rule"), e.get("hush")), "ban": policy(e),
                "enforcement": enforcement(e)} if e["kind"] == HABIT else {}),
            "origin": ORIGINS[e["origin"]["by"]], "values_filled": e["values"] is not None,
            "created_ms": e["created_ms"], "changed_ms": e["changed_ms"]}


def find_facts(conn: Connection, q: str | None) -> list[dict]:
    """Active records matching any requested term or an explicit, effective person link."""
    mine, asked = active(conn, (FACT,)), (q or "").split()
    if not asked:
        return mine
    links = people.aliases(asked, [e for e in mine if not period.coming(e["line"])], [])
    words = {people.term(w) for w in [*asked, *links]}
    words.discard("")
    return [e for e in mine if (line := people.term(e["line"])) and any(w in line for w in words)]


# ───────────── 提示词里的习惯 ─────────────

HABITS_VERSION = "habits2"
HABITS = "他定下的习惯（他要你以后都照着办的做法；编号：一句）：\n<<<\n{lines}\n>>>\n"
HABIT_PROP = {"type": ["string", "null"]}


def for_model(entries: list[dict]) -> list[dict]:
    """按生效日期提供习惯。结构化规则也可作为本地证据，安全上限仍由内核强制执行。"""
    return _bans_first([e for e in entries if not period.coming(e["line"])])


def block(entries: list[dict]) -> str:
    """提示词里的习惯那一段；没有习惯是空字符串。"""
    return HABITS.format(lines="\n".join(f"{e['id']}：{e['line']}" for e in entries)) if entries else ""


def offered(entries: list[dict]) -> dict[str, dict]:
    return {e["id"]: e for e in entries}


def pick(raw, given: dict[str, dict]) -> dict | None:
    """只能引用本次实际提供的习惯，不能把不存在的依据记成自主决定。"""
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in given:
        raise BadAnswer("invalid_habit_reference")
    return given[raw]


# ───────────── 一件事是不是一条习惯说的那一类 ─────────────
