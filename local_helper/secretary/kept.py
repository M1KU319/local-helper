"""别往外说的一查：发出去以前再看一遍，要发的里面说没说到他说过别往外说的事（docs/秘书网关.md「别往外说的一查」）。

授权（consent.py）照出处认：出自他说过别往外说的那几处的，不发。出处认不出的，字还在：他说过「我在谈跳槽，别告诉别人」，隔了很多轮、在另一个对话里
自己新问一句「给青栎的 HR 写封信」；聊天窗口被录了屏；哪一段漏记了出处。所以发以前再看一遍字，不管这段字从哪儿来：说到了，就不发。
它只会收紧，什么都放不开；认不认得出靠模型，不能替掉出处。

比什么（consent.secrets，和问 Gemini 以前弹不弹框同一份名单）：他说过别往外说的每一句，还没认过说没说的也算。
  · 「刚才说的别告诉别人」自己没说是什么事：带上同一次谈话里他另外说的，由模型对上
  · 一整类授权与具体秘密可能共存。不给原句做关键词豁免，具体内容由本机核验，授权状态由内核单独执行。
  · 备忘还没转成字：不知道他说了什么，当说到了
看哪些字：要发的每一条，前几轮的历史也在内；代号换回真名再看，不然公司、人名对不上。
怎么问：本机模型，几句一起问（AT_ONCE），问到每一句都比过。答得不成样子，当说到了；连不上照常抛，这一轮出错，什么都不发。一句都没有，不问。

在哪儿查（都在问完以后、真发以前，拿着收件的锁再数一遍名单，多了一句就不发，不在锁里问模型）：
  网关的一轮      Gateway._prepare 的最后一步。说到了：只在本机答（stay kept），留底的 kept 写着说到的是哪几处，不抄那几句
  点了“这次发”    Gateway.resend。说到了：不发（withdrawn）。那个对话里点以前说的不算，别处说的照算：卡片上只写了是哪几类，没给他看全文
  发的那一刻      Gateway._stream 断言要发的每一条都查过（covers）：以后多一条发出去的路，也绕不过去
  锁屏上的回答    banner：说到了，只写「有一件事要跟你说」。问完以后他又说了一句的也是
"""

from __future__ import annotations

import json
import re

from psycopg import Connection
from psycopg_pool import ConnectionPool

from ..abort import Abort
from ..projections.gateway_codes import TURN
from ..pseudonym import CODE_RE, Codebook, canonical, normalize
from ..inference import BadAnswer, ContextLimit, ModelUnavailable, NotPermitted, schema
from . import FACT, HABIT, consent, period
from .consent import Secret

VERSION = "kept-2"
AT_ONCE = 10                # 一次最多比几句：一次比 40 句漏得多。平常说过的不到 10 句，就是问一次
CHARS = 60_000              # 一次最多几个字（那几句和同一次说的）：一条备忘、贴进来的一段可以很长

def _to_compare(conn: Connection, here: consent.Round | None, clicked: tuple[str, int] | None) -> list[Secret]:
    """要比的每一句：一样的一句只比一次。"""
    return list({_key(x): x for x in consent.secrets(conn, here, clicked) if not x.lost}.values())


def _key(x: Secret) -> tuple:
    """哪一句：同一条记住的事改过几版、字没动的，是一句。"""
    return x.kind, x.id, x.line, x.around


def text(messages: list[dict], codes: list[dict]) -> str:
    """要发的全文，系统提示词不算（每次都一样，是程序自己写的），代号换回真名。"""
    return "\n\n".join(x for role, x in _real(messages, codes) if role != "system")


def _real(messages: list[dict], codes: list[dict]) -> list[tuple[str, str]]:
    """每一条：谁说的，换回真名的字。系统提示词照原样：里面的代号是举例。"""
    book = Codebook(codes)
    return [(m["role"], m["content"] if m["role"] == "system" else CODE_RE.sub(lambda x: book.value(canonical(x)) or x[0], m["content"])) for m in messages]


def _batches(lines: list[Secret]) -> list[list[int]]:
    """分几次问：一次最多 AT_ONCE 句、CHARS 个字；自己就超过的一句，单独问。"""
    out, chars = [], 0
    for i, x in enumerate(lines):
        n = len(x.line) + sum(map(len, x.around))
        if not out or len(out[-1]) == AT_ONCE or chars + n > CHARS:
            out.append([])
            chars = 0
        out[-1].append(i)
        chars += n
    return out


def told(assistant, lines: list[Secret], text: str, abort: Abort | None = None) -> tuple[set[int], list[dict | None]]:
    """问本机模型：text 里说到了 lines 的第几句。返回（第几句，每次问的 token 数）。答得不成样子：BadAnswer；连不上：ModelUnavailable。"""
    from ..gateway import plain             # 网关也用这个文件
    out, usage = set(), []
    for batch in _batches(lines):
        ids = {str(n): i for n, i in enumerate(batch, 1)}
        shown = "\n".join(f"{n}：{plain(lines[i].line)}" + (f"（同一次还说了：{'；'.join(map(plain, lines[i].around))}）" if lines[i].around else "") for n, i in ids.items())
        context = dict(lines=shown, text=re.sub(">{3,}", "›››", re.sub("<{3,}", "‹‹‹", text)))
        ans, used = assistant.read("kept", context,
                                   schema(told={"type": "array", "items": {"type": "string", "enum": list(ids)}}), abort)
        got = ans.get("told")
        if not isinstance(got, list) or any(n not in list(ids) for n in got):
            raise BadAnswer("认要发的里面说没说到他说过别往外说的事，回答不对", json.dumps(ans, ensure_ascii=False))
        out |= {ids[n] for n in got}
        usage.append(used)
    return out, usage


class Look:
    """发一份以前的一查：at 查，later 拿着锁再数一遍，covers 发的那一刻对一遍。"""

    def __init__(self, pool: ConnectionPool, assistant, *, here: consent.Round | None = None, clicked: tuple[str, int] | None = None, abort: Abort | None = None):
        """here：正在办的那一轮；clicked：他点“这次发”的那一下（consent.secrets）。"""
        self.pool, self.assistant, self.here, self.clicked, self.abort = pool, assistant, here, clicked, abort
        self.told: list[Secret] = []        # 说到了的
        self.odd: str | None = None         # 没认出来有没有说到：为什么。也当说到了
        self.of, self.usage = 0, []         # 比过几句；每次问的 token 数
        self._seen: set[tuple] = set()      # 比过的是哪几句
        self._clear: set[tuple] = set()     # 查过、没说到的那几条消息（_real）

    def at(self, messages: list[dict], codes: list[dict]) -> bool:
        """查要发的这几条（messages，codes 是它的代号对照）。返回能不能发。"""
        with self.pool.connection() as conn:
            lines = _to_compare(conn, self.here, self.clicked)
        self._seen, self._clear, self.of, self.odd = {_key(x) for x in lines}, set(), len(lines), None
        self.told = [x for x in lines if x.line is None]
        if self.told:
            self.odd = "有一条口述备忘还没转成字，不知道里面说没说"
        elif lines:
            try:
                outgoing = text(messages, codes)
                got, usage = told(self.assistant.limited(self.pool, {x.source for x in lines}), lines, outgoing, self.abort)
                # A verbatim copy of a retained protected memory is direct
                # evidence even if the semantic review missed it.
                body = normalize(outgoing)
                got.update(i for i, x in enumerate(lines) if x.kind in (FACT, HABIT)
                           and (quote := period.unmarked(x.line)) and normalize(quote) in body)
                self.told, self.usage = [lines[i] for i in sorted(got)], self.usage + usage
            except NotPermitted:
                self.odd = "他说过的有一句，来源没有获准给本机模型，没法比有没有说到"
            except (BadAnswer, ContextLimit) as e:
                self.odd = f"本机模型答得不成样子，没认出来有没有说到（{type(e).__name__}）"
        if not self.hit:
            self._clear = set(_real(messages, codes))
        return not self.hit

    @property
    def hit(self) -> bool:
        """说到了，或者没认出来有没有说到。"""
        return bool(self.told or self.odd)

    def later(self, conn: Connection) -> bool:
        """查完到这一刻，他又说了一句没比过的（调用方拿着收件的锁，不在这里问模型）。有：这一次不发。"""
        new = [x for x in _to_compare(conn, self.here, self.clicked) if _key(x) not in self._seen]
        if new and not self.hit:
            self.told, self.odd = new, "查完以后他又说了一句，还没比过"
        return bool(new)

    def covers(self, messages: list[dict], codes: list[dict]) -> bool:
        """这几条是不是每一条都查过、没说到。换回真名再对：查完以后代号可能换过号（两轮同时用了一个号，gateway._apart），说的还是那几句。"""
        return self._clear.issuperset(_real(messages, codes))

    def note(self) -> dict:
        """留底里写的：比了几句，说到的是哪几处（总账里的哪一条），没认出来的写为什么。不抄那几句：它彻底删了，这里不能留着。"""
        return {"prompt": VERSION, "of": self.of, "told": [{"kind": x.kind, "id": x.id} for x in self.told], "odd": self.odd}


def banner(pool: ConnectionPool, assistant, message_id: str, body: str) -> str:
    """横幅上写哪一句：照出处认的（consent.banner）以外，一轮的回答（「对话/第几轮」）再看一遍字。说到了、没认出来、连不上本机模型：不写内容。
    提醒、主动消息照出处认就够。问模型的时候不拿着数据库连接；问完再照出处认一次、数一遍名单：这几秒里他又说了别往外说的，也不写。
    这几秒里这条消息删了没有，调用方在这以后看。"""
    with pool.connection() as conn:
        shown = consent.banner(conn, message_id, body)
    if shown == consent.QUIET or "/" not in message_id:
        return shown
    last = Look(pool, assistant)
    try:
        clear = last.at([{"role": "assistant", "content": body}], [])
    except ModelUnavailable:
        return consent.QUIET
    with pool.connection() as conn:
        return consent.banner(conn, message_id, body) if clear and not last.later(conn) else consent.QUIET
