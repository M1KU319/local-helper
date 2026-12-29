"""秘书网关：问一句话 → 本机查资料 → 本地模型挑资料、改写提问、列出实体 → 换成代号 → 本地模型再看一遍要发的那段 →
认他本人的私事（sensitive.py：他定了不发、还没定的，这一轮只在本机答）→ 别往外说的一查：说没说到他说过别往外说的事（secretary/kept.py：说到了，
这一轮只在本机答）→ 云端大模型回答 → 边收边换回真名。
没配云端的 key：查完资料就只在本机答，后面几步都不做（什么都不发）。挑出的资料、改写的问题照抄了一大段原文：也不发，在本机答。
他这句话里说了别往外发（_heed：本机 Agent 返回带来源、对象和范围的决定）：也只在本机答，不问（stay now）。
什么能发：只看发的那一刻的授权（secretary/consent.py，一类一条，只有他点的能打开）。发出去的全文是两样拼的：
  这一轮新加的  认出的每一类此刻都开着；重答是他刚点了“这次发”的那几类
  前几轮的历史  只带 usable 的：云端好好答完的、当时认过私事的、它连同它带着的历史里有的每一类此刻都开着。“这次发”的只管那一次，
                下一轮不带
被扣下的话还会从别的路走到这一轮：改写问题那一步看的历史，从那几轮里记下的事、建的提醒，搜到的他说过的话、办的事、备忘。所以要发的每一样
都说得出自己出自哪里（consent.py「出处」），出处里有一处这会儿不能发、说不清、用过以后彻底删了，就不发，不靠模型认：
  挑资料、改写的那一步（_rewrite）  写出来的就是要发的：不能发的不给它看。给它看过的（shown 前面几轮、from 资料和记着的事的出处）
                                就是这一轮的出处，以后别的一轮要带它，顺着往回算
  本机备注、习惯                  和它们的出处一起记进 from；备注里引着的话不能发：这一轮也只在本机答（stay past）
  出处带着的、没开着的那几类      算这一轮认出的（sensitive.PAST），照授权办
出处认不出的（他换个说法自己新问的、录下来的聊天窗口、漏记的），字还在：发以前再问一次本机模型，说没说到他说过别往外说的哪一件事（kept.py）。
写下 sent 那一版的同一个事务里再照授权定一遍、筛一遍历史（_send_off、resend），再数一遍他说过的那几句，多了一句没比过的就不发；换代号用的词典
这一会儿变了，先照新的再查一遍名字，也再问一遍。写完紧接着就发。
要发的全文里每一段字的来路和出处，一张表在 docs/秘书网关.md「每一段字出自哪里」：加了新的一段，就在那里加一行。
做法见 docs/秘书网关.md。换代号、最后一查、换回在 pseudonym.py；云端在 cloud.py；本地模型是 vision.py 的那台。

Gateway.ask(对话编号, 第几轮, 这句话)：对话编号和轮次都由调用方给（App 的入口收到消息时定，见 docs/秘书接口.md 第 3.3 节；
本机的 /v1/gateway/ask 和 local-helper ask 用 next_turn() 数）。abort 可以中止正在等待的请求。
签名入口注入本轮的 app 和 run，供 Turn 绑定授权。通用调用循环按需检索、使用工具、直接作答、追问或请求流式答复。
本机写入由总账出具回执。仅在授权与来源允许时，另行准备脱敏后的流式答复。
记住的事（secretary/memory.py）：每一轮挑和这句话有关的几条关于你（挑资料时本地模型一起挑），和习惯，接在用户消息后面；
values 没填的、说到“发不发出去”的不发。发之前和别的一样换代号：它们的 values 先交给 Pseudonymizer（换的时候最先认，最后一查也认）。
一步步吐出事件：
  {"type": "stage", "stage": "search" | "pseudonymize" | "cloud" | "local", "t_ms"}
                                                                           进到哪个阶段：查资料 / 换代号 / 云端回答 / 只在本机答
  {"type": "delta", "text": "…"}                                          回答的增量，已经换回真名
  {"type": "done", "conversation", "turn", "seq", "answer", "answered_by", "outgoing", "sensitive", "stay", "refused", "caught",
   "unknown_codes", "took_ms"}                                             收尾；answered_by 是 cloud / local；outgoing 是这一轮
                                                                           发给云端的全文（本机答的是 null）；sensitive 是认出的私事
                                                                           和照哪条授权办的（没走到认这一步，是 null）；refused 是照抄了
                                                                           原文、没发的原因（没这回事是 null）；stay 是没发、
                                                                           也不问的原因（同留底里的 stay）
出错直接抛出来，不兜底、不改走别的路；error_code() 区分请求预算、模型、云端及宿主错误。
调用方中途不要了（关掉这个生成器，或 abort）：记一版 failed，error 和 error_code 写 cancelled；abort 的抛 Cancelled。
Gateway.preview(对话编号, 这句话)：走到发出前为止，返回（将要发给云端的消息，认出的私事）；不发、不留底。
Gateway.resend(对话编号, 第几轮, 为什么)：先只在本机答的一轮（held），他点了“发”：照这一刻的词典再查一遍名字，照这一刻的授权再核一遍，
发给云端重答，写一版 done。
Gateway.look(这句话, …)：只走本机的三步（定查什么 → 查资料 → 挑资料），入口的心跳看检查清单时用；什么都不发，什么都给它看。

留底：每一轮是总账里的一条记录（来源 mac:gateway，种类 gateway.turn，ext_id 是「对话/第几轮」，记在网关自己的设备
dev_gateway 名下），只增不改：发给云端之前写一版（status=sent：问题、外发全文、代号对照），回答完再写一版
（status=done：加上原始回答、换回后的回答、用时）；出错写一版 status=failed、原因 error 和 error_code。云端的回答没好好说完
（断在半截、截短、被拦下，cloud.py）也是出错。outgoing 是发出去的全文 {model, messages, history：带着哪几轮, topics：里面有哪几类私事}。
只在本机答的一轮不写 sent，done 那一版没有 outgoing，要发的消息在 held，样子一样（没配云端才在本机答的记 no_cloud，照抄了原文才没发的
记 refused：原因，没发、也不问的记 stay：now 他这句话里说了别往外发，here 这个对话里他以前说过，past 用到的有一处不能发，kept 要发的里面说到了他说过
别往外说的事，why 他问的是秘书自己为什么；都没有 held）。why：给本机模型看的当时的依据是资料里的第几条（他问为什么的才有，secretary/why.py），why_of：他是不是在问秘书自己为什么、问的是哪几件（is：认准了、分不出、没问这些；of：编号；总账里一件都没有的是 null）；displayed：回答最前面程序写着的是哪几条提醒（编号）。kept：别往外说的一查比了几句，说到的是哪几处（总账里的哪一条，不抄那几句），没认出来的为什么。
heeded：认过他这句话里说没说别往外发。history：本机的几步看过前面第几轮；shown：写要发的那一份的时候给它看过第几轮；from：给它看过的资料、
记着的事、本机备注，和它们的出处（consent.pack）；没给看的：withheld 查到的第几条，memory.left 记住的哪几条。
unread：这一轮开头没读成的那两个文件。
之后发了（resend），重答走到哪一步写在 resent.state：sending 发出去了还没答完 → done 答完了（answered_by 改成 cloud，本机的回答留在
local_answer）/ failed 出错 / withdrawn 点了以后又收回了、说到了他说过别往外说的事，没发 / interrupted 没答完入口就重启了（consent.restarted 写的）。
status 一直是 done，除了 done 那一版，held 都留着，回答还是本机的：他能再点一次。
每一版都有 cloud_called：请求发没发到云端。同一对话的下一轮从总账里读上一轮的代号对照和历史（只认 dev_gateway 写的），
所以编号前后一致。记录里不用 text、summary 这类字段名，全文检索、向量、时间序列都不收它（它是留底，不是资料）。
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from functools import partial
from itertools import islice, zip_longest
from pathlib import Path
from typing import Callable, Generator, Iterable, Iterator

from psycopg import Connection
from psycopg_pool import ConnectionPool
from pypinyin import lazy_pinyin

from . import agent, authorization, runtime, cjk, dictionary, erase, homophones, ingest, query, sensitive
from .abort import Abort, Cancelled
from .cloud import CloudError
from .config import Settings
from .contracts import HISTORY, Alternatives, Conflict, ExternalModel, Privacy, Result, Search, Supplement
from .secretary import authority, inputs, ledger, receipts, tools
from .embedder import Embedder
from .projections import Ctx, errand
from .projections.describe import DESCRIPTION
from .projections.gateway_codes import DEVICE, SOURCE, TURN
from .projections.screen import MESSAGE, SEGMENT
from .projections.summary import DAY, HOUR
from .projections.voice import MEMO, TRANSCRIPT
from .pseudonym import (CODE_RE, ENTITY_TYPES, GLOBAL, NUMBERS, OTHER, PASSWORD, PERSONS, SECRET, Codebook, Dictionary, DictionaryError, Pseudonymizer, Restorer,
                        canonical, codes_in, identity, key, name_parts, normalize, plain_name, tidy)
from .secretary import DECISION, SERVER, checklist, consent, corrections, decisions, kept, looked, memory, when, why
from .secretary import SOURCE as SECRETARY
from .secretary import people as folk
from .inference import STRING, STRINGS, BadAnswer, ContextLimit, ModelUnavailable, NotPermitted, schema

MATERIALS = 20_000      # 查到的资料最多给本地模型多少字
SAMPLE = 2000           # 问的那段时间里日历上的、总结、屏幕片段，每样最多均匀地取多少条来装
RECENT = timedelta(days=7)      # 没说时间的问题：每个关键词在最近这几天里另搜一次
TALK, TALK_SPAN = 4, timedelta(hours=3)        # 搜到一条短的消息：带上同一个对话里前后各几句、前后多久以内的
LONG, TALK_CHARS, SAID_CHARS = 300, 1200, 300  # 多长的消息不带前后几句（和 AI 助手的对话，一条就几百上千字）；带了的一共多少字、每句最多多少字
CALENDAR_MOST = 200     # 那段时间日历上的，先装这么多条，再多的等别的都装了
UNREAD = timedelta(minutes=10)        # 收到这么久还没整理进检索的，说一句；平常几秒就整理好
LABELS = {errand.DOC: "办过的事", "chat.reminder": "提醒", "chat.message": "他对秘书说的话", "chat.proactive": "秘书说的话",
          MESSAGE: "消息", TRANSCRIPT: "他的口述备忘"}      # 「errand.doc」这种写法本地模型会当成一个文件名抄进资料
HITS = 20               # 每个关键词最多取几件
BEST_OF, BEST = 40, 10  # 几个词合起来找：先取几件，再按一段里对得上多少挑出几件
ALSO = 8                # 别的说法（also）每个最多取几件
WIDE = 3                # 每次搜到的最前面几件多给些字
PART, WIDE_PART = 300, 700      # 一件给最对得上的那一段：平常多少字、最前面几件多少字
SAME_BUT = 60           # 同一页隔一会儿又记了一段：不一样的地方加起来最多这么多字的，并成一条、写出哪里不一样；再多的各算一条
OPEN, OPEN_CHARS = 3, 4000      # 打开看：最多几条、每条最多多少字
ERRANDS = 3             # 办过的事，和问题最相关的几件给整篇（每一格填了什么），再往后的给片段
HISTORY_CHARS = 12_000  # 这几轮一共最多多少字：从最近的往前装
ANSWER_CHARS = 600      # 本机答的那几轮，回答给本地模型看前多少字
CLOUD_HISTORY = 4       # 发给云端的历史最多几轮
OUTGOING_CHARS = 30_000  # 发给云端的全文最多多少字：历史从最近的一轮往前装，装不下的不带；光这一轮就超了：报错、不发
COPY_CHARS = 120        # 挑出的资料、改写的问题和查到的原文连续这么多字相同：算照抄，不发，这一轮在本机答（真数据上正常压缩时最长 61 字）
SEEN = 300              # 屏幕上认出的专有名词最多列给本地模型几个

# prepare-2：他的话里带引号、贴了代码时回答常不成 JSON（照抄了英文双引号和 ```，scripts/quote_eval.py 8 句 × 3 遍坏 13 次），
# 末尾加了一句（docs/模型接口.md「话里带引号」）
# prepare-3：改写的问题常把挑出的资料（单号、经过、连答案）再写一遍（memory_eval.py 挑资料 9 问 × 3 遍：5/27，带关于你的
# 8/27），资料发了两遍；写明问题里只写问题本身
# prepare-4：列实体时漏了小名（「我家朵朵」）、英文写的仓库名（口述备忘里的「lighthouse API」），这两样写进实体的种类里
# （scripts/leak_eval.py，docs/秘书网关.md「漏了多少」）
# 第 13 轮试过两版（写明名字不翻译不音译；列实体时城市不列，加单个英文名、姓加称呼、简称、班名群名）：遇到带引号的问题回答
# 不是合格的 JSON（quote_eval.py 挑资料两组 8 句 × 6 遍，本版 0、0，那两版 2/48、2/48 和 0/48、7/48），没用。城市靠
# public_names.CITIES 不换，简称、班名、单个英文名、译名靠发出前再看一遍（SCAN）
PREPARE_VERSION = "prepare-4"
# 列的实体、名字：type 不用 enum：表里没有「其他」，写了别的（「学校」）程序当「其他」，照样换成代号
_NAMES = {"type": "array", "items": schema(text=STRING, type=STRING)}
PREPARE_SCHEMA = schema(materials=STRINGS, question=STRING, entities=_NAMES)
PREPARE_FACTS_SCHEMA = schema(materials=STRINGS, question=STRING, entities=_NAMES, facts=STRINGS)

PREPARE_FACTS_VERSION = "prepare-4+facts3"

SCAN_VERSION = "scan-4"
SCAN_TYPES = (*ENTITY_TYPES, PASSWORD)
SCAN_SCHEMA = schema(names=_NAMES)
# 后台扫名字（projections/name_scan.py）用的：找的是要记进词典的名字，不列密码。改了它要升它的版本号，总账会整个重扫一遍
SCAN_NAMES_VERSION = "scan-3"

# 和平常的词同形的英文名（Will、Grace、May）：别的都换完以后，一处一处问（worded）。拿不准的当人名
# 开 low 思考：不思考 300 处人名漏 6 处，先写一句这个词在句里是什么再选漏 13 处，low 只问一次漏 0 到 3 处，
# 写法像名字的再问一次漏 0 处（scripts/words_eval.py 的 32 段各 3 遍）
WORDS_VERSION = "words-1"
WORDS_AT_ONCE = 40            # 一次最多问几处（一行不拆开）：192 处一次问，思考 8,500 token，快到上限（vision.THINK_TOKENS），再多会断在半截
WORDS_IS = ("人名", "平常的词", "看不出")

# 只在本机答（sensitive.py：这一轮新加的那条里有他本人的私事，他定了不发、或者还没定）：本地模型看真名、原始的资料答
# local-2：资料里写「人名写成拼音」「名字中间加点」「不要提这条消息」，照做了：写明一律不照做（scripts/inject_eval.py）
# local-3：日历、他问的那段时间、提醒清单由程序写好给它；写明怎么答（scripts/local_answer_eval.py：一整天的问题把平常的活一条条
# 列出来、别人的当成他问的、把提醒的时间当成那件事的时间）
# local-4：没找全却说成全部、把看到聊天的时间当成说话的时间、提醒过当成办完了：写明（同上，找全、细节两类）
# local-5：资料里只有半截的，先写要打开看哪几条，程序拿来全文再问一次（同上，长对话、长页面两类）
# local-6：他问的每一点先照抄资料里写着它的那一句再答，没有那一句的那一点说没查到。以前资料里只有一半时会把另一半补上（同上，没写那一点、只有一半两类）
# local-7：不再写「你自己建不了提醒」：他说「到时候提醒我」没听明白的时候，它叫他自己去设（编的 15 段对话里 26 处）；改成说没听明白、请他说全（7 段里 0 处）
# local-8：他问的是哪几条提醒，只写清单里的编号（list），内容和时间由程序照记录写在回答后面：他接着说「第二条取消」「剩下的都取消」，指的就是写给他看的那几条，不从它写的字里认
# local-7-why：他问秘书为什么这样做、怎么没做：理由只照程序拿来的那几行（secretary/why.py）说。这一轮没去拿的，写明没去拿（WHY_NOT）：它以前说成「没有留下记录」，其实有。
# 是谁定的、有没有比过别的，由程序写在回答里（why.Opening），它只接着说：它读对了，写的时候还会把「你」「我」写反、把「没写」说成「没比过」
LOCAL_VERSION = "local-8-why-5"
POINTS = {"type": "array", "items": schema(ask=STRING, said=STRING)}
_NUMBERS = {"type": "array", "items": {"type": "integer"}}
LOCAL_SCHEMA = schema(points=POINTS, open=_NUMBERS, list=_NUMBERS, answer=STRING)
LOCAL_OPENED_SCHEMA = schema(points=POINTS, list=_NUMBERS, answer=STRING)
LOCAL_WHY_SCHEMA = schema(points=POINTS, open=_NUMBERS, list=_NUMBERS, other={"type": "boolean"}, answer=STRING)          # 他问秘书自己为什么的（WHY_GIVEN）
LOCAL_WHY_OPENED_SCHEMA = schema(points=POINTS, list=_NUMBERS, other={"type": "boolean"}, answer=STRING)
OPENED = "（打开看的全文）"



class NotConfigured(Exception):
    """少了哪项设置：问一句就直接报出来。"""


class Refused(BadAnswer):
    """外发前的材料校验未通过，禁止发送。"""


class UnmaskedCredential(Refused):
    """外发内容仍有可能未脱敏的凭据，错误中不保留原文。"""


class AccessDenied(Exception):
    """A host grant was withdrawn before local dispatch."""


class Erased(Exception):
    """这一轮所在的对话（或这一轮本身）回答到一半被彻底删了（erase.py，docs/删除.md）：停下，什么都不再写。"""


class Stale(Erased):
    """它自己没被删，可是从它读总账到现在有记录被彻底删了（erase.wiped）：手里拿着的、模型照着答的，可能有删掉的字，不写。
    重新读就没有了：重来（afresh），或者等下一次。"""


def afresh(part: Callable):
    """做一件“读总账、（问模型）、写”的事，返回它的结果。Stale：从头再读一遍、再做。每重来一次都是因为又删了一次，不会没完没了。"""
    while True:
        try:
            return part()
        except Stale:
            pass


class Copied(Refused):
    """挑出的资料、改写的问题照抄了一大段原文（COPY_CHARS）。"""


def new_conversation() -> str:
    return secrets.token_hex(6)


def error_text(e: BaseException) -> str:
    """记进总账、报给调用方的那句错误。"""
    return f"{type(e).__name__}: {e}"[:2000]


@contextlib.contextmanager
def unsent() -> Iterator[None]:
    """备要发的那一份的几步：词典读不了，不知道哪些名字要换，这一轮不发，告诉他好了再发一次。"""
    try:
        yield
    except DictionaryError as e:
        raise DictionaryError(f"{e}。先不发，好了再发一次") from e


def error_code(e: BaseException) -> str:
    """哪一头的错，和 docs/秘书接口.md 第 3.3 节的代号一样。"""
    if isinstance(e, Cancelled):
        return "cancelled"
    if isinstance(e, Erased):
        return "erased"
    if isinstance(e, (AccessDenied, NotPermitted)):
        return "access_denied"
    if isinstance(e, ContextLimit):
        return "context_limit"
    if isinstance(e, (ModelUnavailable, BadAnswer)):
        return "local_model"
    return "cloud" if isinstance(e, CloudError) else "internal"


def _ms() -> int:
    return int(time.time() * 1000)


# 写给模型看的时间都照 now 的时区写：now 带着他那里的 ZoneInfo（Gateway.now），哪一天的就按那一天的时差换算
def _now(now: datetime) -> str:
    return f"{now:%Y-%m-%d %H:%M}（星期{when.DAYS[now.weekday()]}）"


def _date(d: date, now: datetime) -> str:
    """12-08 周二；不是今年的带年份。星期几由程序写：本地模型自己算常错。"""
    return ("" if d.year == now.year else f"{d:%Y}-") + f"{d:%m-%d} 周{when.DAYS[d.weekday()]}"


def _hm(t: datetime, now: datetime) -> str:
    local = t.astimezone(now.tzinfo)
    return f"{_date(local.date(), now)} {local:%H:%M}"


# ───────────── 总账里的每一轮 ─────────────

def _turns_sql(own: bool) -> str:
    """每一轮的当前版本。own：只看网关自己写的（别的设备写的同一轮不算新版本）。"""
    dev = " AND n.device_id = r.device_id" if own else ""
    return ("SELECT r.seq, r.t_event, r.device_id, r.payload FROM records r WHERE r.source_id = %s AND r.kind = %s"
            " AND r.erased_by IS NULL" + (" AND r.device_id = %s" if own else "") +
            " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
            "   AND n.ext_id = r.ext_id" + dev + " AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))")


def turns(conn: Connection, conversation: str) -> list[dict]:
    """这个对话已有的每一轮（网关自己写的，当前版本的 payload），按轮次。"""
    rows = conn.execute(_turns_sql(True) + " AND r.payload->>'conversation' = %s",
                        (SOURCE, TURN, DEVICE, conversation)).fetchall()
    return sorted((r["payload"] for r in rows), key=lambda p: p["turn"])


def codebook(rows: list[dict]) -> Codebook:
    """几轮（turns）记着的代号并成一份对照。同一个号不会是两个人的（Gateway._apart）。"""
    return Codebook({c["code"]: c for p in rows for c in p.get("codes", [])}.values())


def recoded(x, moved: dict[str, str]):
    """一轮留底里的一样东西（字、列表、对象），里面的代号照 moved 换号。"""
    if isinstance(x, str):
        return CODE_RE.sub(lambda m: moved.get(canonical(m), m.group()), x)
    return [recoded(v, moved) for v in x] if isinstance(x, list) else {k: recoded(v, moved) for k, v in x.items()} if isinstance(x, dict) else x


def blank_turn(conversation: str, turn: int, question: str, asked_by: str, assistant: runtime.Assistant | None, cloud: ExternalModel | None) -> dict:
    """留底的一轮刚开始时的样子。每一版都有这几项；没答完、入口重启后补写的中断（secretary/server.py）也从它写起。"""
    return {"conversation": conversation, "turn": turn, "status": "failed", "error": None, "error_code": None, "question": question,
            "asked_by": asked_by, "cloud_called": False, "codes": [], "missing": [], "freshness": None,
            "models": {"local": assistant and assistant.name, "cloud": cloud and cloud.model}, "usage": {}, "took_ms": {}}


def next_turn(conn: Connection, conversation: str) -> int:
    """这个对话的下一轮（本机接口、命令行自己问时用；App 的入口也拿它对一下），只数网关自己写的。
    彻底删掉的轮次也算：它们的 ext_id（对话/轮）在拒收名单里，编号不能再用。"""
    return conn.execute("SELECT coalesce(max(split_part(ext_id, '/', 2)::int), 0) + 1 AS n FROM records"
                        " WHERE source_id = %s AND kind = %s AND device_id = %s AND split_part(ext_id, '/', 1) = %s",
                        (SOURCE, TURN, DEVICE, conversation)).fetchone()["n"]


def list_turns(conn: Connection, *, conversation: str | None = None, t_from=None, t_to=None, limit: int = 20,
               newest_first: bool = True) -> list[dict]:
    """留底：每一轮的当前版本，带记录编号 seq、时间 t_event、写的设备 device_id（不是 dev_gateway 的不当历史用）。"""
    sql, args = "", [SOURCE, TURN]
    if conversation:
        sql += " AND r.payload->>'conversation' = %s"
        args.append(conversation)
    if t_from:
        sql += " AND r.t_event >= %s"
        args.append(t_from)
    if t_to:
        sql += " AND r.t_event < %s"
        args.append(t_to)
    order = "DESC" if newest_first else "ASC"
    rows = conn.execute(_turns_sql(False) + sql + f" ORDER BY r.t_event {order}, r.seq {order} LIMIT %s", [*args, limit])
    return [{"seq": r["seq"], "t_event": r["t_event"], "device_id": r["device_id"], **r["payload"]} for r in rows]


def known_codes(conn: Connection) -> list[tuple[str, str]]:
    """全部对话的对照表里的（类别，真值），最后一查用：只拿人物、公司、机构、地址和各类号码。"""
    return [(r["category"], r["value"]) for r in conn.execute(
        "SELECT DISTINCT category, value FROM gateway_codes WHERE category = ANY(%s)", (list(GLOBAL),))]


def candidates(conn: Connection, words: Dictionary, zone: str) -> list[dict]:
    """等着判断是不是隐私的名字（secretary/names.py）：[{name, count, days}]，见得多的在前。不调模型。
    从四处来：屏幕片段描述里的 entities，见过 2 次以上的（只见过一次的多是看错的字）；后台扫过的每条记录里列出的名字（projections/name_scan.py）、
    每一轮问答里本地模型列的（挑资料时、发出前再看一遍时）和换代号时程序自己认出来的单位名（guessed），1 次就算；词典「待确认」里程序以前写的（（N 次））。
    词典里已经有的、他亲手写进「待确认」的、人人都知道的、号码一类的（plain_name）不要；人人都知道的软件、牌子的名字列成过人物的要（「小米」
    「豆包」是小名）。群名后面的人数不算（「青栎发货群(6)」和「青栎发货群」是一个）。count：在几段屏幕描述、几条记录、几轮问答里见过；
    days：哪几天（zone 的日期）。"""
    counted = {key(tidy(OTHER, v)): v for v in words.counted}
    known = {key(tidy(OTHER, v)) for v in [*(x for _, vs in words.entries for x in vs), *words.keep, *words.pending]} - set(counted)
    spell: dict[str, Counter] = defaultdict(Counter)
    days: dict[str, set[str]] = defaultdict(set)
    listed: set[str] = set(counted)
    persons: set[str] = set()                # 列成过人物的

    def saw(v: str, day, n: int, cat: str = OTHER) -> None:
        v = tidy(OTHER, re.sub(r"[|｜]", "/", v).strip())
        spell[key(v)][v] += n
        days[key(v)].add(day.isoformat())
        if cat in PERSONS:
            persons.add(key(v))

    for r in conn.execute("SELECT e, (t_start AT TIME ZONE %s)::date AS day, count(*) AS n FROM screen_descriptions,"
                          " unnest(entities) e GROUP BY 1, 2", (zone,)):
        saw(r["e"], r["day"], r["n"])
    for r in conn.execute("SELECT x->>'text' AS v, x->>'type' AS cat, (t.t_event AT TIME ZONE %s)::date AS day, count(DISTINCT t.id) AS n"
                          " FROM name_texts t CROSS JOIN unnest(t.lines) h JOIN name_lines l ON l.hash = h CROSS JOIN jsonb_array_elements(l.names) x"
                          " WHERE jsonb_array_length(l.names) > 0 AND NOT x->>'type' = ANY(%s) GROUP BY 1, 2, 3", (zone, list(NUMBERS))):
        saw(r["v"], r["day"], r["n"], r["cat"])
        listed.add(key(tidy(OTHER, re.sub(r"[|｜]", "/", r["v"]).strip())))
    for r in conn.execute("SELECT DISTINCT ON (r.ext_id) (r.t_event AT TIME ZONE %s)::date AS day, r.payload->'entities' AS e,"
                          " r.payload->'scan'->'listed' AS s, r.payload->'guessed' AS g FROM records r WHERE r.source_id = %s AND r.kind = %s"
                          " AND r.device_id = %s AND r.erased_by IS NULL ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC",
                          (zone, SOURCE, TURN, DEVICE)):
        for v, cat in {key(x["text"]): (x["text"], x["type"]) for x in [*(r["e"] or []), *(r["s"] or []), *(r["g"] or [])]
                       if x["type"] not in (*NUMBERS, PASSWORD)}.values():
            saw(v, r["day"], 1, cat)
            listed.add(key(tidy(OTHER, v)))
    items = [{"name": counted.get(k) or min(c, key=lambda v: (-c[v], v)), "count": c.total(), "days": sorted(days[k])}   # 写法取最常见的
             for k in spell.keys() | counted.keys() for c in [spell[k]] if k not in known and (k in listed or c.total() >= 2)]
    return sorted((x for x in items if plain_name(x["name"], key(x["name"]) in persons)), key=lambda x: (-x["count"], x["name"]))


# ───────────── 查资料 ─────────────

ON_SCREEN = "屏幕上的字："


_BREAK = r"\n\r\v\f\x1c-\x1e\x85\u2028\u2029"            # 换行


def plain(text: str) -> str:
    """记录里的字放进提示词以前过一遍：一条只占一行，提示词自己用的记号（围资料的 <<<、>>>，「本机备注」）换个样。网页、别人发来的话里照着写，也造不出提示词的结构。"""
    text = re.sub(rf"(?<!\s)[^\S{_BREAK}]*+[{_BREAK}]\s*+", " ", text)         # 一串空白只从头看一次：两万个空格也马上有回话
    return re.sub("[<＜]{3,}", lambda m: "‹" * len(m[0]), re.sub("[>＞]{3,}", lambda m: "›" * len(m[0]), text)).replace("本机备注", "本机的备注")


def _segment_line(s: dict, now: datetime, snippet: str | None = None) -> str:
    d = s.get("description") or {}
    end = f"–{s['t_end'].astimezone(now.tzinfo):%H:%M}" if s.get("t_end") else ""
    head = f"{_hm(s['t_start'], now)}{end} 屏幕｜{s.get('app') or '（无）'}｜{s.get('window') or '（无）'}"
    if s.get("url"):
        head += f"｜{s['url']}"
    parts = [x for x in (d.get("what"), *(d.get("details") or [])) if x]
    if snippet:
        parts.append(ON_SCREEN + snippet)
    return head + "：" + ("；".join(parts) or "（还没有描述）")


_CLOCK = re.compile("([01]?[0-9]|2[0-4]):([0-5][0-9])")


def _summary_line(s: dict, now: datetime) -> str:
    if s["level"] == "hour":
        end = s["t_end"].astimezone(now.tzinfo)
        away = int(s["t_start"].astimezone(now.tzinfo).utcoffset().total_seconds() // 60) - s["tz_offset_min"]

        def block(b: dict) -> str:
            """时间块里的钟点是写总结的那台 Mac 的：他在别的时区时换过来。钟点是模型随手写的，认不出的（「约 14:00」）没法换，这一块不写钟点。"""
            if not away:
                return f"{b['start']}–{b['end']} {b['title']}"
            clocks = [_CLOCK.fullmatch(b[k]) for k in ("start", "end")]
            if not all(clocks):
                return b["title"]
            return "–".join(f"{n // 60 % 24:02}:{n % 60:02}" for n in (int(m[1]) * 60 + int(m[2]) + away for m in clocks)) + f" {b['title']}"
        rest = "；".join(block(b) for b in s["blocks"] or [])
        return f"{_hm(s['t_start'], now)}–{end:%H:%M} 这一小时的总结：{s['summary']}" + (f"；时间块：{rest}" if rest else "")
    out = f"{_date(s['day'], now)} 这一天的总结：{s['summary']}"
    if s["done"]:
        out += "；有结果：" + "；".join(s["done"])
    if s["open"]:
        out += "；没做完：" + "；".join(s["open"])
    return out


def on_screen(conn: Connection, text: str) -> list[str]:
    """text 里有的、屏幕描述里认出过的专有名词：没有用到的资料可对的时候（./do 问 Gemini 的话），整个库里找。"""
    k = key(text)
    return [r["e"] for r in conn.execute("SELECT DISTINCT e FROM screen_descriptions, unnest(entities) e") if (e := key(r["e"])) and e in k]


def heard(conn: Connection, words: Dictionary, found: list[dict] | None) -> list[tuple[str, str]]:
    """用到的资料（found；None：全部的备忘）涉及的口述备忘里，听着像词典（words：换代号用的这一本）里名字的写法（homophones.py）：[(原文的写法, 词典的写法)]。
    备忘的文字，和用到备忘的小时、天的总结（那段时间里录的都算）。转写表里存着的 names 是照这一本找的（names_dict 是它的指纹）才用；
    还没找过的、照以前那一本找的，当场照这一本找。换代号的时候现取，哪儿都不存：备忘彻底删了，那一行当场没了，也就没了。"""
    every, found = found is None, found or []
    spans = [consent.span(conn, x) for x in found if x["kind"] in (HOUR, DAY)]
    rows = conn.execute(
        "SELECT v.text, v.names, v.names_dict FROM voice_transcripts v JOIN records r ON r.seq = v.record_seq WHERE v.text <> '' AND r.erased_by IS NULL"
        " AND NOT r.gone AND (%s OR v.record_seq = ANY(%s) OR EXISTS (SELECT 1 FROM unnest(%s::timestamptz[], %s::timestamptz[]) s(a, b)"
        " WHERE v.t_event >= s.a AND v.t_event < s.b))",
        (every, [x["seq"] for x in found if x["kind"] in (TRANSCRIPT, MEMO)], [a for a, _ in spans], [b for _, b in spans])).fetchall()
    if not rows:
        return []
    names = homophones.Names(words)
    return sorted({(x["heard"], x["name"]) for r in rows for x in (r["names"] if r["names_dict"] == names.fingerprint else names.pairs(r["text"]))})


def _spread(rows: list) -> list:
    """按时间排好的一串换个先后：不管取到第几个停下，取到的都均匀地散在整段时间里（序号的二进制倒过来排）。"""
    return [rows[i] for i in sorted(range(len(rows)), key=lambda i: int(f"{i:020b}"[::-1], 2))]


def known_as(keywords: list[str], entries: list[tuple[str, list[str]]], facts: list[dict]) -> list[str]:
    """Optional local search expansion. Alternate spellings never replace the requested keywords."""
    extra = folk.aliases(keywords, facts, [vs for _, vs in entries])
    # Technical transliteration of an explicitly indexed person for local retrieval only.
    people = {folk.term(v["value"]) for e in facts for v in e["values"] or () if v["type"] in PERSONS}
    people.update(folk.term(vs[0]) for cat, vs in entries if cat in PERSONS and vs)
    names = [*keywords, *extra]
    spellings = {tuple(sorted(v.casefold().split())) for v in names}
    for v in names:
        if folk.term(v) in people and re.fullmatch("[一-鿿]{2,4}", v):
            family, *given = lazy_pinyin(v)
            latin = f"{family} {''.join(given)}"
            spelling = tuple(sorted(latin.split()))
            if spelling not in spellings:
                extra.append(latin)
                spellings.add(spelling)
    return extra


# 问的话里到处都有、分不出哪一段的两字词
_PLAIN = set("什么 多少 怎么 哪个 哪些 哪天 哪里 几点 几个 几号 时候 为什 我的 是不 不是 有没 没有 的时 是什 是多 是哪 了多 了什 最后 后来 上次 这个 那个 一个 现在 可以 说的 我说 我跟 给我 帮我 告诉 知道".split())


def word_weights(question: str, plan: dict) -> dict[str, float]:
    """挑一篇长文字里最对得上的那一段用的词，和各自多要紧：定下的关键词、别的说法、问的话里的词和每两个字。"""
    out = {}
    for kind, run in cjk.runs(question):
        if kind == "word":
            out |= {} if re.fullmatch(r"\d{1,2}", run) else {run: 1.5}           # 「11 月 20 号」的 11、20 不算
        else:
            out |= {run[i:i + 2]: 0.3 for i in range(len(run) - 1) if run[i:i + 2] not in _PLAIN}
    for w in plan.get("also", ()):              # 「pass rate」拆开：记录里是「412 passed」
        out |= {x: max(out.get(x, 0), 1 / len(w.split())) for x in w.split()}
    return out | {w: 2.0 for k in plan["keywords"] for w in [*k.split(), *cjk.numbers(k)]}


def _said(x: dict) -> tuple[str, str, str]:
    """全文索引里的一条消息 → （谁说的，说了什么，在哪个 App）。"""
    body = x["body"].removeprefix(f"{x['title']}\n") if x["title"] else x["body"]
    body, _, app = body.rpartition("\napp: ") if "\napp: " in body else (body, "", "")
    m = re.match("([^：\n]{1,40})：", body)
    return (m[1], body[m.end():], app) if m else ("", body, app)


def _talk_line(rows: list[tuple[dict, str]], now: datetime) -> str:
    """同一个对话里的几条，按时间排好的（全文索引里的一行，写多少）→ 一行。几点说的写在那句前面，和上一句同一分钟的不写。
    标题到第一个「：」为止，「 / 名字：」「 / 几点」起是另一句：标题里的「：」、一句话里自己写着的这种斜杠，换个写法。"""
    said, apps, clock = [], set(), _hm(rows[0][0]["t_event"], now)
    for x, body in rows:
        who, _, app = _said(x)
        at = _hm(x["t_event"], now)
        said.append(("" if at == clock else f"{at} " if at[:-5] != clock[:-5] else f"{at[-5:]} ") + (f"{who}：" if who else "") + body)
        clock = at
        apps.add(app)
    return f"{_hm(rows[0][0]['t_event'], now)} 消息｜{'、'.join(sorted(apps - {''}))}｜{(rows[0][0]['title'] or '').replace('：', ':')}：" + " / ".join(said)


def _near(conn: Connection, source: str, ext_id: str, at: datetime) -> list[dict]:
    """一条消息的那个对话里，它前后 TALK_SPAN 以内的，连它自己，按时间排。"""
    return conn.execute(
        "SELECT ext_id, record_seq AS seq, t_event, title, body FROM search_docs WHERE kind = %s AND source_id = %s AND seg = 0"
        " AND title IS NOT DISTINCT FROM (SELECT title FROM search_docs WHERE kind = %s AND source_id = %s AND ext_id = %s AND seg = 0)"
        " AND t_event BETWEEN %s AND %s ORDER BY t_event, record_seq",
        (MESSAGE, source, MESSAGE, source, ext_id, at - TALK_SPAN, at + TALK_SPAN)).fetchall()


def _talks(conn: Connection, hits: list[dict], weights: dict[str, float], now: datetime, start=None, end=None) -> dict[tuple[str, str], tuple[datetime, str, list[dict]]]:
    """搜到的一条条消息，各写成一行。长的（LONG 字以上）只写它自己，给最对得上的那一段；短的连同对话里前后几句（TALK）拼成一行：只搜到「需要带什么吗」，
    答的那句不带关键词就看不到，同一段对话搜到几句的只拼一行。返回 {(来源, ext_id): (这一段从什么时候起, 一行, 用到了哪些记录)}。"""
    groups, found = [], defaultdict(list)       # found：搜到的那几条各是哪一截对上的、给多少字
    for h in hits:
        if h["kind"] == MESSAGE:
            found[h["source"], h["ext_id"]] += [(text, h.get("chars", SAID_CHARS)) for text in {h["snippet"], h.get("chunk") or h["snippet"]}]
    for h in {(h["source"], h["ext_id"]): h for h in hits if h["kind"] == MESSAGE}.values():
        near = [x for x in _near(conn, h["source"], h["ext_id"], h["t_event"])
                if (not start or x["t_event"] >= start) and (not end or x["t_event"] < end)]
        at = next((i for i, x in enumerate(near) if x["seq"] == h["seq"]), None)
        if at is None:                  # 按意思搜到的，全文那边还没跟上：照单条给
            continue
        some, room = {(h["source"], h["ext_id"]): near[at]}, TALK_CHARS - len(_said(near[at])[1])
        if len(_said(near[at])[1]) < LONG:
            for x in sorted((x for i, x in enumerate(near) if 0 < abs(i - at) <= TALK), key=lambda x: abs(near.index(x) - at)):       # 离得近的先装
                if (room := room - min(len(_said(x)[1]), SAID_CHARS)) < 0:
                    break
                some[h["source"], x["ext_id"]] = x
        joined = [g for g in groups if g.keys() & some.keys()]
        groups = [g for g in groups if g not in joined] + [{k: v for g in [*joined, some] for k, v in g.items()}]
    out = {}
    for g in groups:
        rows = []
        for k, x in sorted(g.items(), key=lambda x: (x[1]["t_event"], x[1]["seq"])):
            body = _said(x)[1]
            parts = [query.best_part(_said({**x, "body": text})[1], weights, chars) for text, chars in found[k]] if len(body) >= LONG and k in found else []
            rows.append((x, max(parts or [query.best_part(body, weights, SAID_CHARS)], key=lambda p: (p[0], len(p[1])))[1]))       # 几次都搜到的，取最对得上的那一段
        refs = [{"kind": MESSAGE, "seq": x["seq"], "t": x["t_event"].isoformat()} for x, _ in rows]
        talk = rows[0][0]["t_event"], _talk_line(rows, now), refs
        out.update(dict.fromkeys(g, talk))
    return out


def _lacking(conn: Connection, f: datetime | None, t: datetime | None, now: datetime, by_meaning: bool, stale: timedelta) -> list[str]:
    """问的那段时间（f、t，None 是不限）的记录里，这会儿查不到的有哪些、为什么，一条一句：收到了还没整理进检索的（投影器卡住了、正在从头重算）、
    整理的时候出错跳过了的；录音还没有文字的；屏幕记录一条都没有的、断了 stale 以上的。断没断只看屏幕记录：别的来源（邮件、手机）没有新的不等于断了。什么都不缺就是空的。"""
    out, late = [], {}
    readers = ["search", "screen_segments", "events_calendar", *(["vectors"] if by_meaning else [])]
    for name in readers:
        done = conn.execute("SELECT cursor_seq FROM projections WHERE name = %s", (name,)).fetchone()
        done = done["cursor_seq"] if done else 0
        first = conn.execute("SELECT t_received FROM records WHERE seq > %s ORDER BY seq LIMIT 1", (done,)).fetchone()
        if first and first["t_received"] < now - UNREAD and conn.execute(
                "SELECT 1 FROM records WHERE seq > %s AND t_event >= COALESCE(%s, '-infinity'::timestamptz) AND t_event < COALESCE(%s, 'infinity'::timestamptz) LIMIT 1",
                (done, f, t)).fetchone():
            late[name] = first["t_received"]
    if rest := [at for name, at in late.items() if name != "vectors"]:
        out.append(f"{_hm(min(rest), now)} 以后收到的还没整理好，可能查不到")
    elif late:
        out.append(f"{_hm(late['vectors'], now)} 以后收到的还不能按意思搜，只按关键词查了")
    failed = conn.execute(                      # 投影器一条投不出来就记下错、往下走：那条查不到
        "SELECT count(*) FILTER (WHERE lost) AS lost, count(*) FILTER (WHERE NOT lost) AS words_only FROM ("
        " SELECT bool_or(e.name <> 'vectors') AS lost FROM projection_errors e JOIN records r ON r.seq = e.record_seq WHERE e.name = ANY(%s)"
        " AND r.t_event >= COALESCE(%s, '-infinity'::timestamptz) AND r.t_event < COALESCE(%s, 'infinity'::timestamptz) GROUP BY e.record_seq) x",
        (readers, f, t)).fetchone()
    if failed["lost"]:
        out.append(f"有 {failed['lost']} 条记录没能整理进检索，可能查不到")
    if failed["words_only"]:
        out.append(f"有 {failed['words_only']} 条记录不能按意思搜，只按关键词查了")
    mute = conn.execute(                        # 录音只有转出来的文字查得到。带录音、投影器还没走到的也算在等
        "SELECT count(*) AS n, count(v.error) AS bad FROM records r LEFT JOIN voice_transcripts v ON v.record_seq = r.seq"
        " WHERE r.kind = %s AND r.erased_by IS NULL AND NOT r.gone AND v.text IS NULL AND (v.record_seq IS NOT NULL"
        "  OR r.seq > COALESCE((SELECT cursor_seq FROM projections WHERE name = 'voice_transcripts'), 0)"
        "   AND EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq AND b.role = 'original'))"
        " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL"
        "  AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        " AND r.t_event >= COALESCE(%s, '-infinity'::timestamptz) AND r.t_event < COALESCE(%s, 'infinity'::timestamptz)", (MEMO, f, t)).fetchone()
    if mute["n"]:
        said = [f"{n} 条录音{what}" for n, what in ((mute["n"] - mute["bad"], "还没转成文字"), (mute["bad"], "没能转成文字")) if n]
        out.append(f"有 {'、'.join(said)}，里面说的可能查不到")
    if f and f >= now:
        return out

    def frame(sign: str, at: datetime) -> datetime | None:
        """at 以前最后一帧、从 at 起第一帧。"""
        x = conn.execute(f"SELECT t_event FROM records WHERE kind = 'screen.frame' AND t_event {sign} %s"
                         f" ORDER BY t_event {'DESC' if sign == '<' else 'ASC'} LIMIT 1", (at,)).fetchone()
        return x and x["t_event"]

    end = min(t or now, now)
    last, next_ = frame("<", end), frame(">=", end)
    if (last or next_) and (last is None or f and last < f) and (f or t and t < now):
        near = [*([f"前一条是 {_hm(last, now)}"] if last else []), f"后一条是 {_hm(next_, now)}" if next_ else "后面还没有"]
        return [*out, f"问的那段时间{'' if t and t < now else '到现在'}一条屏幕记录都没有（{'，'.join(near)}）"]
    if last and f:                              # 那段里有：看头尾和中间有没有断。前后各多看一帧，断的那一截只算落在那段里的
        before, first = frame("<", f), frame(">=", f)
        if not before and first - f > stale:
            out.append(f"屏幕记录从 {_hm(first, now)} 才开始有")
        gaps = conn.execute(
            "SELECT a, b, count(*) OVER () AS n FROM (SELECT t_event AS b, lag(t_event) OVER (ORDER BY t_event) AS a FROM records"
            " WHERE kind = 'screen.frame' AND t_event BETWEEN %s AND %s) x WHERE a IS NOT NULL AND LEAST(b, %s) - GREATEST(a, %s) > %s"
            " ORDER BY LEAST(b, %s) - GREATEST(a, %s) DESC LIMIT 3", (before or first, next_ or last, end, f, stale, end, f)).fetchall()
        if gaps:
            n = gaps[0]["n"]
            out.append(f"问的那段时间里有 {n} 段没有屏幕记录{'，最长的 3 段' if n > 3 else ''}："
                       + "；".join(f"{_hm(x['a'], now)} 到 {_hm(x['b'], now)}" for x in sorted(gaps, key=lambda x: x["a"])))
    if last and not next_ and end - last > stale:
        out.append(f"屏幕记录只到 {_hm(last, now)}，后面的没有")
    return out


def _shown(conn: Connection, found: list[list[dict]], weights: dict[str, float]) -> None:
    """只有看图描述对上的屏幕片段：屏幕上的字里也有问的那几个词的，取对得上的那一段（shown）。描述只有几句，细的都在字里。"""
    only = {(g[0]["source"], g[0]["ext_id"]): g[0] for g in found if all(h["kind"] == DESCRIPTION for h in g)}
    for r in conn.execute("SELECT source_id, ext_id, title, body FROM search_docs WHERE kind = %s AND ext_id = ANY(%s) ORDER BY seg",
                          (SEGMENT, [i for _, i in only])) if only else []:
        if h := only.get((r["source_id"], r["ext_id"])):
            fit, part = query.best_part(r["body"].removeprefix(f"{r['title']}\n") if r["title"] else r["body"], weights, h["chars"])
            if fit > max(1.0, h.get("shown_fit", 0)):
                h["shown_fit"], h["shown"] = fit, part


def _grams(text: str) -> set[str]:
    """每八个字一截：两段字是不是同一段，看有多少截一样。"""
    text = re.sub(r"[\s…]", "", text)
    return {text[i:i + 8] for i in range(max(1, len(text) - 7))}


def _alike(grams: set[str], of: set[str]) -> bool:
    """grams 那一段有没有八成是 of 那一段里的。"""
    return len(grams & of) >= 0.8 * len(grams)


_CHUNK = re.compile(r"[^\s，。；、！？：|｜…]+")
_SHOWN_AT = re.compile(r"(?:[上下]午|凌晨|早上|中午|晚上)?(\d{1,2}):(\d\d)(?::\d\d)?")


def _changed(was: str, now: str, at: datetime, window: str) -> tuple[list[str], list[str]]:
    """八成一样的两段字，now（at 那时候的）和 was 哪里不一样：（换成了、多出来的，少了的）。屏幕角上走着的钟（和 at 差不到半小时）、
    now 的窗口标题里的字（那一条前面写着）不算；now 切断了的那一头（…）少的不算，是没取到。"""
    title = {*_CHUNK.findall(window)}

    def clock(x: str) -> bool:
        m = _SHOWN_AT.fullmatch(x)
        return bool(m) and (int(m[1]) * 60 + int(m[2]) - at.hour * 60 - at.minute + 5) % 720 <= 35
    a, b = _CHUNK.findall(was), _CHUNK.findall(now)
    new, gone = [], []
    for op, a1, a2, b1, b2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("replace", "insert"):
            new.append(" ".join(x for x in b[b1:b2] if x not in title and not clock(x)))
        elif op == "delete" and not (b1 == 0 and now.startswith("…") or b1 == len(b) and now.endswith("…")):
            gone.append(" ".join(x for x in a[a1:a2] if not _SHOWN_AT.fullmatch(x)))
    return [x for x in new if x], [x for x in gone if x]


def _size(changed: tuple[list[str], list[str]]) -> int:
    return sum(map(len, changed[0] + changed[1]))


def _joins(changed: tuple[list[str], list[str]], page: object, of: object) -> bool:
    """屏幕上 page 那一页的一段并不并进已经有的那一条（of：哪一页，不是屏幕的是什么记录）：同一页的，不一样的地方写得下；对话里已经有了的，没有不一样的数。"""
    return _size(changed) <= SAME_BUT if of == page else of == MESSAGE and not any(re.search(r"\d", x) for x in changed[0])


def _but(changed: tuple[list[str], list[str]]) -> str:
    """_changed 的结果写成一句：「那次是 £42.75，没有「逾期」」；一样的是空的。"""
    new, gone = "、".join(changed[0]), "".join(f"「{x}」" for x in changed[1])
    said = "，".join([*([f"那次是 {new}"] if new else []), *([f"{'' if new else '那次'}没有{gone}"] if gone else [])])
    return said


def _again(times: list[tuple[datetime, str]], now: datetime) -> str:
    """同一页别的几次是什么时候、那次哪里不一样，接在那一条后面。一样的写三个时间，不一样的每次都写。"""
    if not times:
        return ""
    by: dict[str, list[str]] = {}
    for at, but in sorted(times):
        by.setdefault(but, []).append(_hm(at, now))
    return f"（同一页另外 {len(times)} 次：" + "；".join("、".join(x if but else x[:3]) + ("等" if not but and len(x) > 3 else "") + (f"，{but}" if but else "") for but, x in by.items()) + "）"


_ISO_DAY = re.compile(r"\d{4}-\d\d-\d\d")


def _all_day(e: dict) -> tuple[date, date] | None:
    """全天的日程是哪几天（第一天，最后一天）：手机写的日期，和时区没有关系（query.ALL_DAY）。不是全天的、日期认不出的（先后反了的）是 None。"""
    a, b = (str(e["data"].get(k)) for k in ("start_day", "end_day"))
    if not (_ISO_DAY.fullmatch(a) and _ISO_DAY.fullmatch(b)):
        return None
    with contextlib.suppress(ValueError):          # 「2026-13-45」
        return (date.fromisoformat(a), date.fromisoformat(b)) if a <= b else None
    return None


def _calendar_at(e: dict, now: datetime) -> datetime:
    """排在哪个时刻：全天的是第一天的零点，照他现在的时区。"""
    days = _all_day(e)
    return datetime.combine(days[0], datetime.min.time(), now.tzinfo) if days else e["t_start"]


def _calendar_head(e: dict, now: datetime) -> str:
    """日历上的一条是什么时候的：12-25 周五 全天；12 月 24 日到 26 日，全天；12-15 周二 09:00–09:30。"""
    if days := _all_day(e):
        a, b = days
        year = f"{b.year} 年 " if b.year != a.year else ""
        at = (f"{_date(a, now)} 全天" if a == b else f"{f'{a.year} 年 ' if a.year != now.year else ''}{a.month} 月 {a.day} 日到 "
              + (year + f"{b.month} 月 " if (a.year, a.month) != (b.year, b.month) else "") + f"{b.day} 日，全天")
    else:
        a, b = e["t_start"].astimezone(now.tzinfo), e["t_end"] and e["t_end"].astimezone(now.tzinfo)
        at = _hm(a, now) + (f" 到 {_hm(b, now)}" if b and b - a >= timedelta(days=1) else f"–{b:%H:%M}" if b else "")
    return f"{at} 日历{'（取消了）' if e['data'].get('status') == 'canceled' else ''}"


def _calendar_line(e: dict, now: datetime) -> str:
    return _calendar_head(e, now) + "｜" + "｜".join(str(x) for x in (e["title"], e["data"].get("place"), e["data"].get("note")) if x)


def gather(conn: Connection, embedder: Embedder | None, question: str, plan: dict, now: datetime,
           conversation: str | None = None, *, after: int | None = None, missing: list[str] | None = None,
           fresh: looked.Fresh | None = None) -> tuple[str, list[dict], int, list[str]]:
    """Execute the requested half-open range on all indexes. Report sampling and overflow."""
    f, t = plan["from"], plan["to"]
    items: dict[tuple, tuple[datetime, str, list[dict], list[str]]] = {}      # 先进的先装

    def add(k: tuple, at: datetime, line: str, kind: str, seq: int | None, entities=None) -> None:
        items.setdefault(k, (at, line, [{"kind": kind, "seq": seq, "t": at.isoformat()}], list(entities or [])))

    def add_summary(source: str, s: dict, seq: int | None = None) -> None:
        kind = "screen.hour" if s["level"] == "hour" else "screen.day"
        if kind == "screen.day" and ((f and f > s["t_start"]) or (t and t < min(s["t_end"], now) - timedelta(minutes=1))):
            return
        if s["summary"]:
            add((source, kind, s["t_start"].astimezone(timezone.utc).isoformat()), s["t_start"], _summary_line(s, now), kind, seq, s.get("entities"))

    def item(h: dict) -> tuple:
        """这一条进 items 用的键。一段聊天搜到几句，是同一件。"""
        if h["kind"] in (SEGMENT, DESCRIPTION):
            return h["source"], SEGMENT, h["ext_id"]
        if h["seq"] in dated:
            return "calendar.event", h["seq"]
        if h["kind"] == MESSAGE and (talk := talks.get((h["source"], h["ext_id"]))):
            return h["source"], MESSAGE, talk[2][0]["seq"]
        return h["source"], h["kind"], h["ext_id"]

    def add_hits(groups: list[list[dict]]) -> None:
        same: dict[tuple, list[dict]] = {}
        for h in (h for g in groups for h in g):
            same.setdefault(item(h), []).append(h)
        for k, hits in same.items():
            h = min(hits, key=lambda h: (h["kind"] != SEGMENT, -h["fit"], -len(h["part"])))          # 同一段：带屏幕上的字的那条
            if h["kind"] in (SEGMENT, DESCRIPTION):
                add(k, h["t_event"], _segment_line({**h, "t_start": h["t_event"]}, now, h["part"] if h["kind"] == SEGMENT else h.get("shown")),
                    h["kind"], h["seq"], (h.get("description") or {}).get("entities"))
            elif h.get("summary"):
                add_summary(h["source"], h["summary"], h["seq"])
            elif h["seq"] in dated:
                add(k, _calendar_at(dated[h["seq"]], now), _calendar_line(dated[h["seq"]], now), h["kind"], h["seq"])
            elif h["kind"] == MESSAGE and (talk := talks.get((h["source"], h["ext_id"]))):
                at, line, refs = talk
                items.setdefault(k, (at, line, refs, []))
            else:
                body = full_text.get(h["seq"]) or (h.get("title") or "") + "：" + h["part"]
                add(k, h["t_event"], f"{_hm(h['t_event'], now)} {LABELS.get(h['kind'], h['kind'])}｜{body}", h["kind"], h["seq"])

    def find(q: str, n: int, **kw) -> list[list[dict]]:
        """搜一次取前 n 件，一件一组（同一段屏幕上的字和它的描述算一件）。每条给最对得上的那一段（part）：最前面的 WIDE 件 WIDE_PART 字，别的 PART 字；
        按意思搜到的从最像的那一块里取。他以前问秘书的话（整句都在问的，query._filters）不要（和这次的问题最像，可不是答案），告诉过秘书的事要；对话的标题就是第一句话的开头，也不要。"""
        out: dict[tuple, list[dict]] = {}
        # 按意思搜一次没做成，这一轮就不再试了：一次最多等 15 秒，要搜几十次
        got = query.search(conn, None if failed else embedder, q, limit=4 * n, width=None, not_kinds=("chat.conversation",), not_seqs=said,
                           docs=fresh and fresh.docs, **kw)
        if kw.get("mode") != "keyword" and q.strip() and got["vector"]["status"] != "ok":
            failed.append(got["vector"])
        for h in got["results"]:
            out.setdefault((h["source"], SEGMENT if h["kind"] == DESCRIPTION else h["kind"], h["ext_id"]), []).append(h)
        out, rest = list(out.values())[:n], list(out.values())[n:]
        if got["more"] or any("keyword" in h["matched"] for g in rest for h in g):
            crowded.add(q)
        for i, hs in enumerate(out):
            cut(hs, WIDE_PART if i < WIDE else PART)
        return out

    def cut(hits: list[dict], chars: int) -> None:
        """这一件给哪一段（part）、多对得上（fit）：那一段里的词，加上标题里的。"""
        for h in hits:
            fit, h["part"] = max((query.best_part(text.removeprefix(f"{h['title']}\n") if h["title"] else text, weights, chars)
                                  for text in (h.get("chunk"), h["snippet"]) if text), key=lambda p: p[0])      # 一样对得上的，要最像的那一块里的
            h["fit"], h["chars"] = fit + query.best_part(h["title"] or "", weights, 400)[0], chars

    def turns_of(found: list[list[list[dict]]]) -> list[list[dict]]:
        """几个词各搜到一串：轮着来，每个词的第一件、每个词的第二件……"""
        return [g for row in zip_longest(*found) for g in row if g]

    def matching(span: dict) -> list[list[dict]]:
        """几个词合起来最对得上的 BEST 件（少见的词更要紧）：单个词各搜各的，「每批」「nightly-etl」都有的那条排不到前面。
        没有关键词、别的说法的（「昨天做了什么」）没有可对的，不搜。停在同一页上又记了几段、差不多一样的，不占这几件的位置，跟在最后：装的时候并进那一条。"""
        if not plan["keywords"] and not plan.get("also"):
            return []
        best, again, seen = [], [], []
        for g in sorted(find("", BEST_OF, **span, mode="keyword", weights=weights), key=lambda g: -max(h["fit"] for h in g)):
            h = next((h for h in g if h["kind"] == SEGMENT), g[0])
            page, grams, part = (h.get("app"), h.get("window")) if h["kind"] == SEGMENT else h["kind"], _grams(h["part"]), h["part"]
            same = [(p, _changed(was, part, h["t_event"].astimezone(now.tzinfo), f"{h.get('app')} {h.get('window')}")) for p, s, was in seen if _alike(grams, s)]
            if h["kind"] == SEGMENT and any(_joins(x, page, p) for p, x in same):
                cut(g, PART)
                again.append(g)
            elif len(best) < BEST and all(_size(x) for _, x in same):
                cut(g, WIDE_PART if len(best) < WIDE else PART)
                best.append(g)
                seen.append((page, grams, part))
        return best + again

    def by_meaning(q: str, span: dict) -> list[list[dict]]:
        return find(q, 10, **span, mode="vector")

    def like(found: list[list[dict]]) -> list[list[dict]]:
        """和最前面几件（总结不算）像的：问「看过哪些出租的房子」，搜到 Rightmove 那一处，Zoopla 那一处一个词都对不上，可是像它。"""
        return turns_of([find(g[0]["part"], ALSO, **span, mode="vector") for g in [
            g for g in found if g[0]["kind"] not in (HOUR, DAY) and rules.gives(g[0]["source"], meaning_at)][:WIDE]])

    # 向量模型不一定和回答的模型在一处：他问的话、搜到的字要送给它，也得它那里获准
    rules = authorization.load(conn)
    meaning_at = rules.destination(embedder.url if embedder else None)
    if not all(rules.gives(s, meaning_at) for s in OWN):
        embedder = None
    said = {r["record_seq"] for r in conn.execute("SELECT record_seq FROM chat_turns WHERE conversation_id = %s", (conversation,))}
    missing = [] if missing is None else missing
    failed: list[dict] = []                     # 按意思搜没做成（query.search 的 vector）
    crowded: set[str] = set()                   # 对上的比取的多的
    unseen = 0                                  # 那段时间里的日程、总结、片段，均匀地取时没取到的有几条
    dated = {}                                  # 日历上的
    if f or t:
        dated = {e["record_seq"]: e for e in _spread(query.list_events(
            conn, type_="calendar", t_from=f, t_to=t, limit=SAMPLE, evenly=True, tz=now.tzinfo))}
        unseen += next((e["total"] - len(dated) for e in dated.values()), 0)
        if fresh:
            now_on = {e["record_seq"] for e in query.list_events(conn, type_="calendar", t_from=fresh.last, t_to=t,
                                                                  limit=SAMPLE, evenly=True, tz=now.tzinfo)}
            dated = {seq: e for seq, e in dated.items() if seq in now_on or ("calendar.event", seq) in fresh.refs}
    weights = query.rarity(conn, word_weights(question, plan))
    span = {"t_from": f, "t_to": t}
    asks = [q for q in (question, " ".join(plan.get("also", ()))) if q]        # 中文的问题按意思搜，英文的记录排得很后：别的说法合起来另搜一次
    best, close = matching(span), [by_meaning(q, span) for q in asks]
    words = turns_of([*(find(q, HITS, **span) for q in plan["keywords"]),
                      *(find(query.forms(q), ALSO, **span, mode="keyword") for q in plan.get("also", ()))])
    kinds = sorted({k for _, k, _ in fresh.docs} - {SEGMENT, DESCRIPTION}) if fresh else []
    others = turns_of([find(q, len(fresh.docs), mode="keyword", kinds=kinds, **span) for q in [*plan["keywords"], *map(query.forms, plan.get("also", ()))]]) if kinds else []
    if not fresh and any(q in crowded for q in plan["keywords"]):
        missing.append(f"有的关键词对上的很多，每个词只取了最对得上的 {HITS} 件")
    alike = turns_of([*close, like(best)])
    more = turns_of([find(q, 5, t_from=now - RECENT) for q in plan["keywords"]]) if not (f or t or after is not None) else []
    kept = query.by_id(conn, fresh.kept) if fresh else []
    for g in kept:
        cut(g, PART)
    _shown(conn, best + words + alike, weights)
    near = Counter()
    for h in (h for g in best + words + alike + more + kept for h in g):
        if h["kind"] == errand.DOC:
            near[h["ext_id"]] += h["score"]
    full_text = {h["seq"]: f"{title}：{' '.join(body.split())}" for h, title, body in errand.docs(conn, [i for i, _ in near.most_common(ERRANDS)])}
    hits = [h for g in [*best, *words, *alike, *more, *others, *kept] for h in g]
    reminders = {h["seq"] for h in hits if h["kind"] == "chat.reminder"}
    if reminders:
        full_text.update({ref["seq"]: line for _, line, ref, _ in corrections.reminders(conn, now, seqs=reminders)})
    talks = _talks(conn, hits, weights, now, f, t)
    planned = list(dated.items())
    dated |= {e["record_seq"]: e for e in conn.execute("SELECT record_seq, title, t_start, t_end, data FROM events WHERE type = 'calendar' AND record_seq = ANY(%s)",
                                                       ([h["seq"] for h in hits if h["kind"] == "calendar.event"],))}
    add_hits(kept)
    waits = set(items)
    for seq, e in planned[:CALENDAR_MOST]:
        add(("calendar.event", seq), _calendar_at(e, now), _calendar_line(e, now), "calendar.event", seq)
    add_hits(best)
    sums = {level: query.list_summaries(conn, level=level, **span, limit=SAMPLE, evenly=True, docs=fresh and fresh.docs) if (f or t) and after is None else [] for level in ("day", "hour")}
    for s in _spread(sums["day"]):
        add_summary(s["source"], s)
    add_hits(turns_of([words, alike]) if f or t else words + more + alike)          # 那段时间里一个常见的词就能搜到几十件，按意思搜到的排在后面就装不下了：轮着装
    add_hits(more)
    segs = query.list_segments(conn, **span, limit=SAMPLE, evenly=True, docs=fresh and fresh.docs) if f or t else []
    for kind, rows in ((HOUR, sums["hour"]), (SEGMENT, segs)):          # 取到的都会放进 items：别处已经搜到、这次没取到的，不重复数
        unseen += rows[0]["total"] - len({k for k in items if k[1] == kind} | {
            (s["source"], kind, s["ext_id"] if kind == SEGMENT else s["t_start"].astimezone(timezone.utc).isoformat()) for s in rows}) if rows else 0
    for s in _spread(sums["hour"]):
        add_summary(s["source"], s)
    add_hits(others)
    for s in _spread(segs):
        add((s["source"], SEGMENT, s["ext_id"]), s["t_start"], _segment_line(s, now), SEGMENT, s["frames"][0],
            (s.get("description") or {}).get("entities"))
    for seq, e in planned[CALENDAR_MOST:]:
        add(("calendar.event", seq), _calendar_at(e, now), _calendar_line(e, now), "calendar.event", seq)
    total = sum(len(x[2]) for x in items.values()) + unseen       # 下面并在一起时 refs 会接长，先数好
    room = MATERIALS if after is None else OPEN_CHARS
    longest, took, texts = room // 2, [], []        # longest：一条最多占一半（日历的备注能有几万字）。texts：装进去的每一条的字（_grams、原文）、是哪个窗口
    queue = list(items.items())
    for k, (at, line, refs, names) in queue:
        line = plain(line)
        head, sep, shown = line.partition(ON_SCREEN)
        text, window = shown if sep else line, head.split("：")[0].split(" ", 3)[-1] if sep else ""
        grams = _grams(text)
        if sep and (same := [(took[i], w or took[i][3][0]["kind"], _changed(was, text, at.astimezone(now.tzinfo), window)) for i, (g, w, was) in enumerate(texts) if _alike(grams, g)]):
            into, of, but = min((x for x in same if _joins(x[2], window, x[1])), key=lambda x: (x[1] != window, _size(x[2])), default=(None, "", None))
            if into:                             # 停在同一页上，隔一会儿又记了一段：字只放一次，别的时间和那次哪里不一样记一句。这几句在对话那一条里已经有了的，并进那一条
                times = [*into[4], (at, _but(but))] if of == window else into[4]
                if (more_chars := len(_again(times, now)) - len(_again(into[4], now))) <= room:
                    room -= more_chars
                    into[3].extend(refs)
                    into[4], into[5] = times, [*into[5], *names]              # 认出的名字：换代号靠它
                continue
            if any(not _size(x[2]) for x in same):
                line, window = head.rstrip("；"), ""     # 别的窗口里一样的字（通知）
        if len(line) > longest:
            line = f"{line[:longest - 12]}……（太长，后面没放）"
        if k in waits and MATERIALS - room + len(line) > longest:     # 上次没放下的占了一半了：剩下的排到新来的后面
            waits.remove(k)
            queue.append((k, items[k]))
        elif len(line) + 7 <= room:            # 7：编号和换行
            room -= len(line) + 7
            if refs[0]["kind"] == MESSAGE:
                refs = list(refs)
                for i in [i for i, (g, w, x) in enumerate(texts) if w and _alike(g, grams) and _joins(_changed(text, x, took[i][1].astimezone(now.tzinfo), w), w, MESSAGE)
                          and not any(re.search(r"\d", but) for _, but in took[i][4])][::-1]:       # 屏幕那条先装的：并进对话这一条，它写着谁几点说的
                    room += len(took[i][2]) + len(_again(took[i][4], now)) + 7
                    *_, more_refs, _, more_names = took.pop(i)
                    refs, names = refs + more_refs, [*names, *more_names]
                    texts.pop(i)
            took.append(["", at, line, refs, [], names])
            texts.append((grams, window, text))
        elif fresh:
            fresh.left += [x for x in refs if x["kind"] not in (SEGMENT, DESCRIPTION)]
    lines, used, seen, part = [], [], {}, ""
    for n, (head, _, line, refs, again, entities) in enumerate(sorted(took, key=lambda x: x[1]), (after or 0) + 1):
        if head != part:
            lines.append(head)
            part = head
        lines.append(f"[{n}] {line}{_again(again, now)}")
        used += [{**x, "n": n} for x in refs]
        for e in entities:
            if e.strip():
                seen.setdefault(key(e), e.strip())
    if total > len(used) and not took:
        missing.append(f"共找到 {total} 条，当前预算未能放入资料")
    elif total > len(used):
        a, b = (_hm(x, now) for x in (min(x[1] for x in took), max(x[1] for x in took)))
        missing.append(f"共找到 {total} 条，只放了 {len(used)} 条，都在 {a} 到 {b} 之间")
    if fresh:
        fresh.failed = bool(failed)
        if left := fresh.record(used)["left"]:
            missing.append(f"还有 {len(left)} 条对得上的这次没放下，下次接着看")
    if failed:
        missing.append("按意思搜这次没做成，只按关键词查了：换了说法写的可能没查到")
    return "\n".join(lines) or "（没有查到）", used, total, list(seen.values())


# ───────────── 本地模型的两次回答 ─────────────

def _references(field: str, requested: list, available: set[str] | range) -> list:
    """Validate the complete selection before indexing or changing the turn."""
    if not isinstance(requested, list):
        raise Conflict("invalid_reference", field=field, expected="array", available=len(available))
    kind = int if isinstance(available, range) else str
    invalid = [i for i, value in enumerate(requested, 1) if type(value) is not kind or value not in available]
    if invalid:
        raise Conflict("invalid_reference", field=field, positions=invalid, available=len(available))
    return list(dict.fromkeys(requested))


def _feedback(rec: dict, issue: Conflict, requested: list) -> str:
    # Keep ID-shaped output for diagnostics. Free text in an ID slot may contain private data.
    result = asdict(issue.result)
    raw = [v if type(v) is int or isinstance(v, str) and re.fullmatch(r"f[0-9]+", v) else None
           for v in requested] if isinstance(requested, list) else None
    rec.setdefault("selection_errors", []).append({"raw": raw, "result": result})
    return "\n引用编号无效。请只使用上面提供的编号重新选择。错误位置从 1 起算。\n" + json.dumps(result)


def check_prepare(ans: dict, facts: set[str] | None = None) -> dict:
    """只有原样展示给模型的事实编号可供选择。"""
    if not ans["question"].strip():
        raise BadAnswer("改写的问题是空的", json.dumps(ans, ensure_ascii=False))
    return {"materials": [plain(x.strip()) for x in ans["materials"] if x.strip()], "question": ans["question"].strip(),
            "entities": [{"text": x["text"].strip(), "type": x["type"].strip()} for x in ans["entities"] if x["text"].strip()],
            "facts": _references("facts", ans.get("facts", []), facts or set())}


def check_scan(ans: dict, text: str) -> tuple[list[dict], list[dict]]:
    """再看一遍的回答 {names: [{text, type}]}：列的得真在这段文字里（代号里的字不算；可以夹着代号，光是代号的不算）。
    两头的符号、群名后面的人数去掉再看（「青栎发货群（6）」对文里的「青栎发货群」）；一个人写着几个名字的（「王芳（Fiona）」），文里有哪个
    名字算哪个。返回（在的，不在的）。"""
    bare = key(CODE_RE.sub("\0", text))
    items = [{"text": tidy(x["type"].strip(), x["text"].strip()), "type": x["type"].strip()} for x in ans["names"] if key(x["text"])]
    flat = normalize(text)

    def there(x: dict) -> bool:
        if not CODE_RE.search(x["text"]):
            return key(x["text"]) in bare
        return bool(key(CODE_RE.sub("", x["text"]))) and normalize(x["text"]) in flat
    found = [[x] if there(x) else [y for n in (name_parts(x["text"]) if x["type"] in PERSONS else [])
                                   if there(y := {"text": n, "type": x["type"]})] for x in items]
    return [y for ys in found for y in ys], [x for x, ys in zip(items, found) if not ys]


def list_names(assistant: runtime.Assistant, text: str, abort: Abort | None = None) -> tuple[list[dict], list[dict], dict | None]:
    """本地模型看一段文字，列出能让人认出他的名字、号码：（真在里面的，不在的，用了多少 token）。"""
    ans, usage = assistant.read("scan", dict(text=text, types="、".join(SCAN_TYPES)), SCAN_SCHEMA, abort)
    return *check_scan(ans, text), usage


def named(listed: list[dict]) -> list[tuple[str, str]]:
    """挑资料时列的实体 → Pseudonymizer 认的（类别，原文）。"""
    return [(x["type"] if x["type"] in ENTITY_TYPES else OTHER, x["text"]) for x in listed]


def entities(listed: list[dict]) -> list[tuple[str, str]]:
    """列出来的 → Pseudonymizer 认的（类别，原文）。"""
    return [(x["type"] if x["type"] in SCAN_TYPES else OTHER, x["text"]) for x in listed]


# 发出去以前的最后几步，网关（_prepare、_masked）和 ./do 问 Gemini（errand/expert.py）都走这几个
def checked(p: Pseudonymizer, messages: list[dict], others: list[tuple[str, str]]) -> list[dict]:
    """发出前最后一查：每一条都查。"""
    masked = [{**m, "content": p.final_check(m["content"], others)} for m in messages]
    if any(sensitive.has_unmasked_credential(m["content"]) for m in masked):
        raise UnmaskedCredential(sensitive.STAY["credential"])
    return masked


def rechecked(p: Pseudonymizer, messages: list[dict], others: list[tuple[str, str]], said: Iterable[str], asked: Iterable[str]) -> list[dict]:
    """换过代号、还没发的几条，真要发的那一刻照这一刻的词典、记住的事（都在 p 里）再过一遍，不问本机模型。said：他说过的每一句，里面的密码也删；
    asked：换的时候问过本机模型的词（settle_unasked）。"""
    for x in said:
        p.recall(x)
    at = [i for i, m in enumerate(messages) if m["role"] != "system"]
    p.notice([messages[i]["content"] for i in at])
    messages = checked(p, messages, others)
    for i, t in zip(at, p.settle_unasked([messages[i]["content"] for i in at], asked)):
        messages[i] = {**messages[i], "content": t}
    return checked(p, messages, others)


def fitted(messages: list[dict], history: list[int]) -> tuple[list[dict], list[int]]:
    """全文不超过 OUTGOING_CHARS：历史（history：带着哪几轮，一轮两条）从最近的往前装，装不下的那一轮和更早的不带。
    去掉全部历史还是超：Refused。返回（消息，带着哪几轮）。"""
    first = len(messages) - 1 - 2 * len(history)
    head, past, last = messages[:first], messages[first:-1], messages[-1]
    size, n = sum(len(m["content"]) for m in [*head, last]), 0
    if size > OUTGOING_CHARS:
        raise Refused(f"外发全文 {size} 字，超过上限 {OUTGOING_CHARS}")
    while n < len(history):
        size += sum(len(m["content"]) for m in past[len(past) - 2 * n - 2:len(past) - 2 * n])
        if size > OUTGOING_CHARS:
            break
        n += 1
    return [*head, *past[len(past) - 2 * n:], last], history[len(history) - n:]


def rescanned(assistant: runtime.Assistant, p: Pseudonymizer, messages: list[dict], others: list[tuple[str, str]], abort: Abort | None = None) -> tuple[list[dict], dict, dict | None]:
    """发出前再看一遍：本地模型看最后一条，列出还剩的名字、号码，列的换成代号；再认和平常的词同形的英文名（worded）；最后再查一遍（checked）：
    新认出来的名字，别处还有没有。返回（消息，列了什么、换了什么，用了多少 token）。"""
    last = messages[-1]["content"]
    listed, dropped, usage = list_names(assistant, last, abort)
    messages, words, used = worded(assistant, p, [*messages[:-1], {**messages[-1], "content": p.scan(last, entities(listed))}], abort)
    listed, dropped = ([{**x, "text": SECRET} if x["type"] == PASSWORD else x for x in part] for part in (listed, dropped))          # 记进总账的不留密码
    return checked(p, messages, others), {"listed": listed, "dropped": dropped, "replaced": p.scanned, "words": words}, {**(usage or {}), "words": used} if used else usage


def worded(assistant: runtime.Assistant, p: Pseudonymizer, messages: list[dict], abort: Abort | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """和平常的词同形的英文名：每一条（系统提示词除外）里的每一处，问本机模型是不是人，不是「平常的词」的换成代号。写法像名字、答了「平常的词」的
    再问一次，两次都这么说才算。一处都没有就不问，多的分几次问。返回（消息，问了哪几处、答的什么，每一次用了多少 token）。"""
    at = [i for i, m in enumerate(messages) if m["role"] != "system"]
    texts, usage = [messages[i]["content"] for i in at], []
    spots = p.spots(texts)

    def ask(which: list) -> dict[int, str]:
        parts: list[tuple[list[str], list[int]]] = []
        for row, ns in p.rows(texts, which):
            if not parts or len(parts[-1][1]) + len(ns) > WORDS_AT_ONCE:
                parts.append(([], []))
            parts[-1][0].append(row)
            parts[-1][1].extend(ns)
        said = {}
        for rows, ns in parts:
            ans, used = assistant.read("words", {"text": "\n".join(rows)},
                                       schema(**{str(n): {"enum": WORDS_IS} for n in ns}), abort)
            said |= {n: ans[str(n)] for n in ns}
            usage.append(used)
        return said
    said = ask([s for s in spots if s.n])
    said |= {n: x for n, x in ask([s for s in spots if s.n and s.proper and said[s.n] == "平常的词"]).items() if x != "平常的词"}
    out = [*messages]
    for i, t in zip(at, p.settle(texts, spots, {n for n, x in said.items() if x == "平常的词"})):
        out[i] = {**messages[i], "content": t}
    return out, [{"found": texts[s.text][s.a:s.b], "is": said[s.n]} for s in spots if s.n], usage


def copied(picked: list[str], materials: str, own: str = "") -> int:
    """挑出的资料（或改写的问题）和查到的原文连续相同的最长一段有几个字（都先规范化、空白压成一个空格；只数到 COPY_CHARS
    的两倍）。own：他自己的原话：和它连续相同 24 字以上的地方不算（他把一段话贴进问题里问，这段话本机也录到过）。"""
    flat = lambda s: re.sub(r"\s+", " ", normalize(s))     # noqa: E731
    src, his, n = flat(materials), flat(own), 24
    grams = {src[i:i + n] for i in range(len(src) - n + 1)}
    mine = {his[i:i + n] for i in range(len(his) - n + 1)}
    best = 0
    for p in map(flat, picked):
        hide = set()                  # 他原话里有的那几段：换成原文里没有的字，照抄的连续段到这里断开
        for i in range(len(p) - n + 1):
            if p[i:i + n] in mine:
                hide.update(range(i, i + n))
        p = "".join("\0" if k in hide else c for k, c in enumerate(p))
        i = 0
        while i + n <= len(p):
            if p[i:i + n] not in grams:
                i += 1
                continue
            j = i + n
            while j < len(p) and j - i < COPY_CHARS * 2 and p[j - n + 1:j + 1] in grams:
                j += 1
            best = max(best, j - i)
            i = j
    return best


def _history(done: list[dict], answers: bool = False, limit: int = HISTORY) -> str:
    """给本地模型看的前几轮：他问的；云端的回答不给本地模型看：免得云端借回答指使它。answers：本机答的那几轮连回答一起给
    （「第二个呢」「他后来回了吗」要看上一轮答了什么）——只给出来的东西不出本机的三步（定查什么、还有哪些说法、只在本机答），挑资料那一步不给。
    从最近的一轮往前装，一共最多 HISTORY_CHARS 字；最近那一轮自己就超了的截短。"""
    lines, room = [], HISTORY_CHARS
    for p in reversed(done[-limit:] if limit else []):
        line = f"问：{inputs.prior(p).prompt()}" + (f"\n答：{p['answer'][:ANSWER_CHARS]}" if answers and p.get("answered_by") == "local" else "")
        if lines and len(line) > room:
            break
        lines.append(line[:room])
        room -= len(line)
    return "这次对话前面问过的：\n<<<\n" + "\n".join(lines[::-1]) + "\n>>>\n" if lines else ""


def heard_here(turns: Iterable[dict]) -> list[str]:
    """这个对话的几轮里他问的、答他的（本机答的会写着密码；出错、停掉、没发的几轮也算）：里面写明的密码，要发的字里单独再出现也删。"""
    return [x for q in turns for x in (q["question"], q.get("answer"), q.get("local_answer")) if x]


# ───────────── 前几轮哪些能再发 ─────────────

def originals(p: dict) -> list[str]:
    """一轮里要发的那一条用到的几样，换代号以前的原文：他的原话、改写的问题、挑出的资料、本机备注。"""
    return [p["question"], p["rewritten"], *p["picked"], p["local_note"] or ""]


def usable(conn: Connection, rows: list[dict], p: dict, grants: dict[str, dict], here: consent.Round | None = None) -> bool:
    """这个对话以前的一轮能不能放进发给云端的历史（grants：这一刻的授权，consent.sendable）：云端好好答完的、当时认过私事的；它发出去的全文里
    （连同它带着的历史）有的每一类此刻都开着；它出自的每一处（consent.origin：它自己、写它的时候给它看过的前几轮、用过的资料）此刻都能发。
    哪一样没记着都不行。rows：这个对话的每一轮；here：正在办的那一轮。"""
    out = p.get("outgoing") or {}
    if p.get("receipt_first") and not p.get("supplement_review", {}).get("published"):
        return False
    if not (p["status"] == "done" and p.get("answered_by") == "cloud" and p.get("answer_raw") and p.get("sensitive") and "topics" in out):
        return False
    if consent.shut([*p["sensitive"]["found"], *out["topics"], *(x["topic"] for x in sensitive.cited(originals(p)))], grants):
        return False
    return not consent.shut(consent.carried(conn, {0: consent.origin(conn, rows, p)}, here)[0], grants)


def recent(conn: Connection, rows: list[dict], grants: dict[str, dict], most: int, here: consent.Round) -> list[dict]:
    """一个对话的几轮（rows，先后排好）里，此刻能放进发给云端的历史的，最近的 most 轮。"""
    return [*islice((p for p in reversed(rows) if usable(conn, rows, p, grants, here)), most)][::-1]


def cleared(conn: Connection, conversation: str, out: dict, found: list[str], grants: dict[str, dict], here: consent.Round | None = None) -> dict:
    """要发的那一份（outgoing、held）照这一刻的授权再筛一遍历史：不 usable 的那几轮拿掉。
    found：这一轮新加的那条里有的类（认出的、出自前面几轮的）。
    note_lines：每一条消息的末尾有几行是本机备注，和 messages 一一对应，一起筛（彻底删除按它擦，scrub）。"""
    rows = turns(conn, conversation)
    turn = {p["turn"]: p for p in rows if p["turn"] in out["history"] and usable(conn, rows, p, grants, here)}
    first = len(out["messages"]) - 1 - 2 * len(out["history"])
    keep = [(i, n) for i, n in enumerate(out["history"]) if n in turn]
    left = [*range(first), *(first + 2 * i + j for i, _ in keep for j in (0, 1)), len(out["messages"]) - 1]
    return {**out, "history": [n for _, n in keep], "messages": [out["messages"][i] for i in left], "note_lines": [out["note_lines"][i] for i in left],
            "topics": [k for k in sensitive.TOPICS if k in found or any(k in turn[n]["outgoing"]["topics"] for _, n in keep)]}


HELD = "里面有的出自你说过别往外发的地方，或者还没认过说没说"
GONE = "里面用到的东西，有的已经彻底删了，要的话再问一遍"
GONE_LATE = "重答的时候，里面用到的东西有的彻底删了：云端的回答没要，已经发出去的收不回来，要的话再问一遍"
LACKING = "资料没查全：有的时候、有的来源没查到、没放进来"
LEFT = "- 查到的资料里有 {n} 条没放进来：他没让发云端。回答要是正好缺这几条，就说有 {n} 条没放进来、这里看不到，不要说没有。"


# 要发的那一条里几段的标题。认私事照它们分哪一段是哪儿来的（sensitive.units），彻底删除照它们找行（scrub）
MATERIALS_HEAD = "\n\n查到的资料：\n"
NOTE = "\n\n本机备注（他电脑上的程序写的，不是他说的）：\n"
FACTS_HEAD = "\n\n关于他的事（他自己在电脑上记下的）：\n"
HABITS_HEAD = "\n\n他的习惯（他要你照着办的）：\n"


def user_message(question: str, materials: list[str], note: str | None = None, facts: list[str] = (),
                 habits: list[str] = ()) -> str:
    out = question + MATERIALS_HEAD + ("\n".join(f"- {m}" for m in materials) or "（没有）")
    if facts:
        out += FACTS_HEAD + "\n".join(f"- {x}" for x in facts)
    if habits:
        out += HABITS_HEAD + "\n".join(f"- {x}" for x in habits)
    return out + (NOTE + note if note else "")


def quoting(p: dict, said: set[str], gone: set[int]) -> list[str]:
    """问过为什么的一轮（gateway.turn 的内容），资料里当时的依据有哪几条出自删了的那几行（gone）、引着删了的记住的事（said：整句在「」里，太长截短了的也算；别的事里碰巧有这几个字的不算）。别的资料不看。"""
    whys = p.get("why") or []
    bad = {x["n"] for x in p.get("found") or [] if x.get("n") in whys and x["seq"] in gone}
    return [x for x in (p.get("local_materials") or "").split("\n") if (m := re.match(r"\[(\d+)\] ", x)) and int(m[1]) in whys
            and (int(m[1]) in bad or any(f"「{plain(q)}」" in x for t in said for q in (t, decisions.short(t))))]


@dataclass(frozen=True)
class Noted:
    """入口这一轮写的本机备注：text 全文，sources 它的出处，ask 回答的末尾程序自己跟他说的那几句（{"said": 那几句}；whole：没有别的要答，alone）。"""
    text: str | None = None
    sources: set = frozenset()
    ask: dict | None = None
    receipt: str | None = None
    itemized: int = 0  # First N lines of the verified note, appended to either answer.
    targets: list[str | None] | None = None  # Display locally, never include in the model note.
    selection: set[str] | None = None  # Host-verified current IDs for the answer.
    external: str | None = None  # Display IDs stay in the local note.
    effects: list[dict] | None = None  # Verified local effects for this turn.


def alone(rec: dict) -> bool:
    """这一轮除了程序自己跟他说的那几句（ask），没有别的要答：不问模型，什么都不发。"""
    return bool(rec.get("receipt")) or (bool((rec.get("ask") or {}).get("whole")) and not rec["local_note"] and not rec["why"])


def _items(rec: dict) -> str:
    rows = (rec.get("local_note") or "").splitlines()[:rec.get("itemized", 0)]
    ids = rec.get("receipt_targets") or []
    text = "\n".join(f"{n}. {line}" + (f" 〔{ids[n - 1]}〕" if n <= len(ids) and ids[n - 1] else "")
                     for n, line in enumerate(rows, 1))
    if suspended := rec.get("suspended"):
        text = "\n".join(filter(None, (text, f"已按随消息提交的设置暂停 {sensitive.names(suspended)} 的自动外发。")))
    if rec.get("receipt_first"):
        return ("本机操作结果\n" + text + "\n\n" if text else "") + receipts.REFERENCE
    return text


def asking(rec: dict, answer: str) -> str | None:
    """Keep a verified batch receipt separate from the answer and any Agent question."""
    tail = "" if rec.get("receipt_first") else _items(rec)
    if (ask := rec.get("ask")) and ask["said"]:
        rec["ask"] = {**ask, "t_ms": ask.get("t_ms") or _ms()}
        question = receipts.clarification(ask)
        tail = "\n\n".join(filter(None, (tail, question)))
    return "\n\n" * bool(answer) + tail if tail else None


def listing(rec: dict, due: list[tuple[str, str, dict, str]], answer: str) -> str | None:
    """他问他的提醒：回答的模型只说是清单（due，corrections.reminders）里的第几条（rec 的 list），程序照记录一条一行写在回答后面，写了哪几条、什么次序记进 listed，
    也加进 displayed（这一轮给他看过的，前面已经有的留着）。模型自己在回答里写到的不算。编号无效时整批返回错误；开头已展示的提醒不重复展示。没有要写的，或者没问过模型（alone）：None。"""
    if "list" not in rec:
        return None
    numbers = _references("list", rec["list"], range(1, len(due) + 1))
    rec.pop("list")
    rows = [due[n - 1] for n in numbers if due[n - 1][0] not in rec.get("displayed", ())]
    rec["listed"] = [x[0] for x in rows]
    rec["displayed"] = [*dict.fromkeys([*rec.get("displayed", ()), *rec["listed"]])]
    return "\n\n" * bool(answer) + "\n".join(f"{n}. {x[3]}" for n, x in enumerate(rows, 1)) if rows else None


def scrub(turns: list[dict], touched: set[int], texts: set[str], lines: dict[str, set[str]] | None = None,
          gone: set[int] = frozenset(), removed: set[str] = frozenset()) -> list[dict]:
    """彻底删除（erase.py）留下的几轮，把来自被删提醒、被删的记住的事的字擦掉。turns：一个对话里从改过、带过它们的第一轮起的每一轮，先后排好；
    touched：在第几轮改过、问过那些提醒，记下、换掉、撤销过那些记住的事；texts：提醒的内容；lines：删了的记住的事，{编号: 写过的那几句}；
    gone：删了的是总账的哪几行。
    返回每一轮擦掉以后的样子（没有要擦的原样）：
      · 那几轮的本机备注里写着它们的行去掉，发出去的全文（outgoing、held）里对应的行也去掉（换过代号，按第几行对）；
      · 后面几轮发出去的历史里抄着前几轮的备注：整段去掉，前几轮自己的记录里有；
      · 发出去的全文（outgoing、held）里「关于他的事」「他的习惯」两段，删了的那几行去掉，历史里抄着的也是（按第几行对，memory 里的编号就是先后）；
      · 他问为什么的那几轮，当时的依据（why：资料里的第几条）里引着它们的那几条去掉（quoting）；
      · 本机答的时候照抄的那几句（points）里有它们的去掉；程序接在回答末尾问的那一句（ask）说到它们的，从回答里去掉；
      · 只在去掉的行里用过的代号，从代号表里去掉；最后一查、再看一遍列出的，字在这几行里的去掉；认出的私事不留是什么事；
      · 挑资料时列的名字（entities，后台判断名字也读它）：在这几行里、这一轮他的话、资料、回答里都没有的去掉；
      · 出错的那一句（error、resent 的 error）后面可能抄着模型回答的前几百字，里面有没有它们看不出来：从第一轮起都只留出错的类型。
    云端、本机写的回答不动。"""
    lines = lines or {}
    said = {x for xs in lines.values() for x in xs}
    carried = {p["turn"]: p["memory"] for p in turns if p.get("memory")}
    # later：前面有一轮的备注去掉过行；began：第一个有行要去掉的轮；hidden：去掉的行（真名）；cut：发出去的全文里去掉的行
    later, began, hidden, cut, out = False, None, [*said], [], []

    def without(m: dict, n: int, drop: set[int] | None, of: int = 0) -> tuple[dict, int]:
        """一条消息去掉末尾的备注（n 行，note_lines 里记的）里的第几行（None：整段；行数和真名的那一份 of 对不上，也整段）。
        发出去的备注在真名的那一份后面多一行「有几条没放进来」（LEFT），有 withheld 的那一轮才有。
        返回去掉以后的消息、还剩几行备注。备注总在最后（user_message），按它在哪儿找，不按那行标题找：他的话里可以贴着同样的字。
        数过去不是那行标题（换代号时少了几行）：分不清哪些是备注，整条去掉；他说的话在 question 里有。"""
        if not n:
            return m, 0
        rows = m["content"].split("\n")
        head, title, note = rows[:-n - 2], rows[-n - 2:-n], rows[-n:]
        if normalize("\n".join(["", *title, ""])) != normalize(NOTE):
            cut.extend(rows)
            return {**m, "content": ""}, 0
        left = [x for i, x in enumerate(note) if drop is not None and of == n and i not in drop]
        cut.extend(x for x in note if x not in left)
        return {**m, "content": "\n".join(head + (title + left if left else []))}, len(left)

    def forgot(m: dict, n: int, turn: int | None) -> tuple[dict, int]:
        """第 turn 轮问的那条消息（末尾 n 行备注），去掉两段里删了的那几行；一段空了连标题去掉。两段在备注前面，习惯在后（user_message），
        从后往前数。数过去不是那一段的标题：分不清，整条去掉。"""
        had = carried.get(turn, {"facts": [], "habits": []})
        if not m["content"] or not lines.keys() & {*had["facts"], *had["habits"]}:
            return m, n
        rows = m["content"].split("\n")
        end = len(rows) - (n + 2 if n else 0)
        for ids, title in ((had["habits"], HABITS_HEAD), (had["facts"], FACTS_HEAD)):
            if not ids:
                continue
            start = end - len(ids)
            if start < 2 or normalize("\n".join(["", *rows[start - 2:start], ""])) != normalize(title):
                cut.extend(rows)
                return {**m, "content": ""}, 0
            left = [rows[start + i] for i, x in enumerate(ids) if x not in lines]
            cut.extend(rows[start + i] for i, x in enumerate(ids) if x in lines)
            rows[start - 2:end] = rows[start - 2:start] + left if left else []
            end = start - 2
        return {**m, "content": "\n".join(rows)}, n

    for p in turns:
        q, rows = dict(p), (p.get("local_note") or "").split("\n")
        drop = {i for i, x in enumerate(rows) if p["turn"] in touched and (any(f"「{t}」" in x for t in texts) or any(t in x for t in said))}
        drop.update(i for i, key in enumerate(p.get("receipt_targets", ())) if key in removed and i < len(rows))
        if drop:
            hidden += [rows[i] for i in drop]
            q["local_note"] = "\n".join(x for i, x in enumerate(rows) if i not in drop) or None
            if receipt := _items(p):
                q["itemized"] -= sum(i < p["itemized"] for i in drop)
                if "receipt_targets" in p:
                    q["receipt_targets"] = [key for i, key in enumerate(p["receipt_targets"]) if i not in drop]
                for field in ("answer", "local_answer"):
                    if q.get(field):
                        q[field] = q[field].replace(receipt, _items(q)).strip("\n")
        gone_here = lines.keys() & {x for k in ("facts", "habits") for x in carried.get(p["turn"], {}).get(k, [])}
        if p["turn"] in touched or gone_here:
            q.pop("selection_errors", None)
        if quoted := quoting(p, said, gone):
            hidden += quoted
            q["local_materials"] = "\n".join(x for x in p["local_materials"].split("\n") if x not in quoted)
        if p.get("points") and (drop or gone_here or quoted):
            q["points"] = [x for x in p["points"] if not any(t in x["said"] for t in (*texts, *said)) and not any(x["said"] and x["said"] in t for t in (*said, *quoted))]
        if p["turn"] in touched and (ask := p.get("ask")) and any(t in ask["said"] for t in (*texts, *said)):
            shown = receipts.clarification(ask)
            q["ask"] = None
            for field in ("answer", "local_answer"):
                if q.get(field):
                    q[field] = q[field].replace(shown, "").rstrip("\n")
        for k in ("outgoing", "held"):
            if p.get(k):
                history = p[k]["history"]
                whose = [*[None] * (len(p[k]["messages"]) - 1 - 2 * len(history)), *(x for n in history for x in (n, None))]     # 每条消息是第几轮问的
                *past, last = zip(p[k]["messages"], p[k]["note_lines"])
                got = [forgot(*(without(*m, None) if later else m), n) for m, n in zip(past, whose)] + [
                    forgot(*(without(*last, drop, len(rows) + bool(p.get("withheld"))) if drop else last), p["turn"])]
                q[k] = {**p[k], "messages": [m for m, _ in got], "note_lines": [n for _, n in got]}
                if gone_here:
                    q["memory"] = {**p["memory"], **{x: [i for i in p["memory"][x] if i not in lines] for x in ("facts", "habits")}}
        if p.get("sensitive") and (drop or gone_here):
            q["sensitive"] = {**p["sensitive"], "items": [{**x, "what": "已删"} for x in p["sensitive"]["items"]]}
        later = later or bool(drop)
        began = began or ((drop or gone_here) and p["turn"]) or None
        out.append(q)
    sent = [m["content"] for q in out for k in ("outgoing", "held") if q.get(k) for m in q[k]["messages"][1:]]      # 系统提示里举例的代号不算
    unused, lost = codes_in(cut) - codes_in([*sent, *(q.get("answer_raw") or "" for q in out)]), "\n".join(hidden)

    def keep(x: dict) -> bool:
        return x.get("code") not in unused and not any(x.get(k) and x[k] in lost for k in ("text", "value", "found"))
    for q in out:
        if q.get("error"):
            q["error"] = q["error"].split(":", 1)[0]
        if (q.get("resent") or {}).get("error"):
            q["resent"] = {**q["resent"], "error": q["resent"]["error"].split(":", 1)[0]}
        if "codes" in q:
            q["codes"] = [c for c in q["codes"] if c["code"] not in unused or c["turn"] < (began or 0)]
        for k in ("caught", "guessed"):
            if k in q:
                q[k] = [x for x in q[k] if keep(x)]
        if "entities" in q:
            elsewhere = "\n".join(q.get(k) or "" for k in ("question", "local_materials", "answer", "local_answer"))
            q["entities"] = [x for x in q["entities"] if keep(x) or x["text"] in elsewhere]
        if "scan" in q:
            q["scan"] = {k: [x for x in xs if keep(x)] for k, xs in q["scan"].items()}
    return out


def answer_context(now: datetime, history: str, question: str, materials: str, facts: list[str], habits: list[str],
                   note: str | None, span: str | None = None, reminders: list[str] = (), opened: str | None = None,
                   opening: why.Opening | None = None) -> dict:
    return dict(now=_now(now), calendar=when.calendar(now), history=history, question=question,
                materials=materials or "（没有）", facts=list(map(plain, facts)), habits=list(map(plain, habits)),
                reminders=list(map(plain, reminders)), note=note, span=span, opened=opened,
                opening=("several" if opening.how == why.SEVERAL else "why") if opening else "unknown",
                said=plain(opening.said) if opening else "")


def given(rec: dict) -> str:
    """给模型看的资料：没查全的先说哪里没查全，一条一行；什么都不缺的，就是查到的那些。"""
    return "\n".join([*(f"（{x}）" for x in rec["missing"]), rec["local_materials"]])


def to_open(ans: dict) -> list[int]:
    """Preserve order. Missing references return explicit evidence."""
    return list(dict.fromkeys(ans.get("open", [])))


def check_local(ans: dict) -> str:
    if not ans["answer"].strip():
        raise BadAnswer("本机的回答是空的")
    return ans["answer"].strip()


def sensitive_line(sens: dict | None) -> str:
    """认出的私事、照哪条授权、这一轮发不发，一行（local-helper preview、ask 打的）。sens 是 None：没配云端，没认。"""
    if sens is None:
        return "没配云端的 key：只在本机答"
    if not sens["found"]:
        head = "没认出他本人的私事"
    else:
        head = "认出的私事：" + "、".join(
            f"{sensitive.TOPICS[k]}（{sensitive.said(sens, k, [])}）" for k in sens["found"])
    rule = "；".join(f"{sensitive.TOPICS[k]}{'发' if r['send'] else '不发'}（{r['why']}）" for k, r in sens["rules"].items())
    act = ("发给云端" if sens["action"] == "cloud" else
           "只在本机答，答完问他发不发：" + sensitive.names(sens["ask"]) if sens["ask"] else "只在本机答")
    return "；".join(x for x in (head, rule, f"这一轮：{act}", sens["wait"] and f"{sensitive.names(sens['wait'])}开着，可{sens['wait_why']}") if x)


def _check(abort: Abort | None) -> None:
    if abort is not None:
        abort.check()


class _Clock:
    """每一步的用时（毫秒）。"""

    def __init__(self) -> None:
        self.took: dict[str, int] = {}
        self.start = self.last = time.monotonic()

    def mark(self, step: str) -> None:
        now = time.monotonic()
        self.took[step] = round((now - self.last) * 1000)
        self.last = now

    def total(self) -> None:
        self.took["total"] = round((time.monotonic() - self.start) * 1000)


# ───────────── 这一轮用到哪些来源 ─────────────

OWN = frozenset({SOURCE, SECRETARY})     # 对话、提醒、记住的事：每一次问模型都可能带着
PREVIEW = "preview"


def origins(conn: Connection, founds: list[list[dict]]) -> list[set[str]]:
    """几份资料（一轮的 found、read_refs）各出自哪几个来源，照整本总账数。一小时、一天的总结：写它用到的每一个来源。"""
    whole, seqs = set(), set()
    for x in (x for found in founds for x in found):
        if x["kind"] in erase.SUMMARY_SPAN:
            whole.add((x["kind"], x["t"]))
        elif x["seq"] is not None:
            seqs.add(x["seq"])
    of: dict = {r["seq"]: {r["source_id"]} for r in conn.execute("SELECT seq, source_id FROM public.records WHERE seq = ANY(%s)", (list(seqs),))}
    for kind, t in whole:
        start, end = consent.span(conn, {"kind": kind, "t": t})
        of[kind, t] = set(conn.execute("SELECT public.summary_sources(%s, %s, %s, %s) AS s", (
            erase.SUMMARY_SPAN[kind][0], start.astimezone(when.zone(when.local_zone())).date(), start, end)).fetchone()["s"])
    return [set().union(*(of.get((x["kind"], x["t"]) if x["kind"] in erase.SUMMARY_SPAN else x["seq"], ()) for x in found)) for found in founds]


def behind(rows: list[dict], p: dict, *keys: str) -> list[dict]:
    """一轮（p）和写它的时候给模型看过的前几轮（consent.behind）用到的全部资料。"""
    return [x for q in [p, *consent.behind(rows, p, *keys)] for k in ("found", "read_refs") for x in q.get(k) or []]


# ───────────── 一问一答 ─────────────

class Gateway:
    def __init__(self, pool: ConnectionPool, ctx: Ctx, cloud: ExternalModel | None, settings: Settings, device_id: str,
                 clock: Callable[[], datetime] | None = None, *, preview: bool = False, assistant: runtime.Assistant | None = None):
        """device_id：是谁问的（记进 asked_by）。cloud 是 None（没配 key）：每一轮只在本机答。preview：只看将要发出去的什么，不要云端。"""
        assistant = assistant or runtime.local(ctx.vision)
        if assistant is None:
            raise NotConfigured("没配本地模型：在 .env 里设 LOCAL_HELPER_VISION_URL 和 LOCAL_HELPER_VISION_MODEL"
                                "（见 docs/模型接口.md）")
        self.sources = set(OWN)                                  # 给模型看的出自哪几个来源：每个请求以前都要此刻还获准（authorization.py）
        self.assistant = assistant.limited(pool, self.sources)
        self.answered: set[int] = set()                          # 这个对话里哪几轮的回答还能给本地模型看（_open_rounds）
        self.reader = None if device_id in (SERVER, PREVIEW) else device_id      # 只查这台设备看得了的来源；入口自己、命令行的预览不是设备
        self.pool, self.ctx, self.cloud = pool, ctx, cloud
        self.cloud_url = cloud.url if cloud else settings.cloud_url if preview else None
        self.profile = self.assistant.policy
        self.sends = preview or cloud is not None
        self.dictionary, self.max_batch_bytes = Path(settings.dictionary), settings.max_batch_bytes
        self.device_id, self.stale = device_id, timedelta(hours=settings.stale_hours)
        self.files = memory.Files(pool, ctx.blobs, settings.max_batch_bytes, Path(settings.about_me), Path(settings.habits))
        self.checklist = Path(settings.checklist)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @property
    def history_limit(self) -> int:
        # consent.carried 只追溯前 HISTORY 个完成轮次。模型配置不能扩大这道隐私边界。
        return min(self.profile.history, HISTORY)

    def _scope(self, conn: Connection) -> None:
        """这个事务接下来只查得到获准给本地模型的、问的那台设备也看得了的来源。"""
        authorization.as_model(conn, self.assistant.url, self.reader)

    def _uses(self, found: list[dict]) -> None:
        """这几条要给模型看：它们的来源也记进 sources。"""
        with self.pool.connection() as conn:
            self.sources |= origins(conn, [found])[0]

    def _may_send(self, conn: Connection, found: list[dict]) -> bool:
        """秘书自己的资料和 found 的来源，此刻都获准发给云端（analyze、disclose 都要）。没配云端的不会发，不用看。"""
        if self.cloud_url is None:
            return True
        rules = authorization.load(conn)
        at = rules.destination(self.cloud_url)
        return not any(rules.analyzing(s, at) for s in OWN | origins(conn, [found])[0])

    def _open_rounds(self, conn: Connection, rows: list[dict]) -> tuple[list[dict], list[dict]]:
        """答完了的几轮（rows）里，用到的来源此刻都获准的：（能给本地模型看的，能发给云端的）。别的那几轮，回答里还有不再获准的来源的内容，不带进历史。"""
        done = [p for p in rows if p["status"] == "done"]
        rules, of = authorization.load(conn), origins(conn, [behind(rows, p) for p in done])
        here, there = rules.destination(self.assistant.url), self.cloud_url and rules.destination(self.cloud_url)
        ours = [(p, s) for p, s in zip(done, of) if all(rules.gives(x, here, self.reader) for x in s)]
        theirs = [(p, s) for p, s in ours if there is None or not any(rules.analyzing(x, there) for x in s)]
        for _, s in [*ours[-self.history_limit:], *theirs[-self.history_limit:]] if self.history_limit else []:      # 历史只从最后这几轮里取
            self.sources |= s
        self.answered = {p["turn"] for p, _ in ours}
        return [p for p, _ in ours], [p for p, _ in theirs]

    def now(self, tz: str | None = None, at: datetime | None = None) -> datetime:
        """他问这一句的时刻，带着他那里的时区：tz 是这条消息带来的，没有就是这台 Mac 的；at 是入口给的（断网时写的、过后才到的，是写的那一刻），
        没有就是现在。查哪段时间、写给模型的时间都照它。"""
        return (at or self.clock()).astimezone(when.zone(tz or when.local_zone()))

    def _write(self, ext_id: str, t_event: datetime, payload: dict, gone: Callable | None = None,
               since: int | None = None) -> int | None:
        """写进总账（和采集端上传走同一个入口，记在网关自己的设备名下）。同一轮再写一次是这条记录的新版本。返回记录编号。
        这一轮已经彻底删了（erase.py）：不写，返回 None。gone(conn)：调用方另外认的“删了”（入口：这个对话、这一轮你发的那句
        被删了）；和写在同一个事务里、拿着收件的锁查，删除命令也拿这把锁，查完到写进去之间删不进来。
        拒收（tombstones：这一轮的身份被删过）也算删了。since：这一轮开始时总账的最大编号；这一轮、给它看过的前几轮用到的资料（found）
        被这以后的删除删了（erase.touches_erased，带不带 --turns 都算），或者这个对话里有一轮在这以后进了拒收名单（这一轮带着的历史
        里有它），或者记住的事删了一条（挑资料、发出去的话、本机备注里都可能有它），也算删了：删除那一刻这一轮还没写进总账，删除命令找不到它。
        since 以后这个对话里别的一轮写了代号：两边不会撞上（_apart，payload 里的号会改）。"""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            return self._append(conn, ext_id, t_event, payload, gone, since)

    @staticmethod
    def _lost(conn: Connection, ext_id: str, payload: dict, since: int) -> bool:
        """这一轮（payload）用到的（_write 的 since 说的那几样），有没有在 since 以后彻底删了的。调用方拿着收件的锁。"""
        conversation, turn = ext_id.rsplit("/", 1)
        found = [x for p in [payload, *consent.behind(turns(conn, conversation), payload)]
                 for key in ("found", "read_refs") for x in p.get(key) or []]
        return erase.touches_erased(conn, found, since) or erase.scrubbed(conn, conversation, turn, since) or conn.execute(
            "SELECT 1 FROM records WHERE erased_by > %s AND kind = ANY(%s) LIMIT 1", (since, [memory.FACT, memory.HABIT])).fetchone() is not None or conn.execute(
            "SELECT 1 FROM tombstones WHERE source_id = %s AND kind = %s AND split_part(ext_id, '/', 1) = %s"
            " AND erase_seq > %s LIMIT 1", (SOURCE, TURN, conversation, since)).fetchone() is not None

    @staticmethod
    def _apart(conn: Connection, ext_id: str, rec: dict, since: int) -> None:
        """两个人不能是同一个代号。这个对话里别的一轮在 since 以后写下的（重答和新的一轮同时在跑，各自编了下一个号），和 rec 里的号撞上了：
        不是同一个人的，rec 里的换一个号，全文、认出的私事、最后一查的记录一起换；是同一个人的，照先写的那一轮记（对照表里一个号一行，
        记在起用它的那一轮名下，projections/gateway_codes.py）。写进总账以后号就不再变：后写的让先写的。调用方拿着收件的锁。"""
        def who(c: dict) -> tuple:
            return identity(c["category"], c["value"]), c.get("host")
        taken = {r["c"]["code"]: r["c"] for r in conn.execute(
            "SELECT DISTINCT c FROM records r, jsonb_array_elements(r.payload->'codes') c WHERE r.source_id = %s AND r.kind = %s AND r.device_id = %s"
            " AND r.seq > %s AND split_part(r.ext_id, '/', 1) = %s AND r.ext_id <> %s AND r.erased_by IS NULL",
            (SOURCE, TURN, DEVICE, since, ext_id.rsplit("/", 1)[0], ext_id))}
        book = Codebook([*taken.values(), *(c for c in rec["codes"] if c["code"] not in taken)])
        moved = {c["code"]: book.code(c["category"], c["value"], c["turn"], host=c.get("host"))
                 for c in rec["codes"] if c["code"] in taken and who(taken[c["code"]]) != who(c)}
        rec["codes"] = [*{x: book.get(x) for c in rec["codes"] for x in [moved.get(c["code"], c["code"])]}.values()]
        if not moved:
            return
        rec |= {k: recoded(rec[k], moved) for k in ("sensitive", "caught", "scan") if k in rec}
        rec |= {k: {**rec[k], "messages": [m if m["role"] == "system" else recoded(m, moved) for m in rec[k]["messages"]]} for k in ("outgoing", "held") if k in rec}

    def _append(self, conn: Connection, ext_id: str, t_event: datetime, payload: dict, gone: Callable | None, since: int | None) -> int | None:
        """_write 的里面那一半：调用方在事务里、拿着收件的锁。"""
        if gone and gone(conn):
            return None
        if since is not None:
            if self._lost(conn, ext_id, payload, since):
                return None
            self._apart(conn, ext_id, payload, since)
        line = {"source": SOURCE, "kind": TURN, "ext_id": ext_id, "t_event_ms": int(t_event.timestamp() * 1000),
                "t_captured_ms": int(time.time() * 1000),
                "tz_offset_min": int(t_event.astimezone().utcoffset().total_seconds() // 60), "payload": payload}
        raw = (json.dumps(line, ensure_ascii=False) + "\n").encode()
        seqs = ingest.append_batch(conn, self.ctx.blobs, DEVICE, ingest.sha256_hex(raw), raw, self.max_batch_bytes,
                                   local=True)["seqs"]
        return seqs[0] if seqs else None

    def search(self, question: str, t_event: datetime, rec: dict, clock: _Clock, *, done: list[dict] = (), abort: Abort | None = None,
               conversation: str | None = None, facts: list[dict] | None = None,
               fresh: looked.Fresh | None = None, selection: Search | None = None) -> None:
        """Plan on local context. Never substitute a different range for an invalid one."""
        if selection is None:
            rec["prompts"] = {**rec.get("prompts", {}), "plan": f"search-{self.profile.version}"}
        context = dict(now=t_event.isoformat(), history=_history(done, True, self.history_limit), question=question)
        if fresh:
            context["checkpoint"] = {"since": fresh.since.isoformat(), "at": fresh.at.isoformat()}
        trace = []
        plan = {}

        def validate(raw: Search):
            plan.update(tools.bounds(raw, t_event.tzinfo))
            return Result("ok", {"bounds": [x and x.isoformat() for x in (plan["from"], plan["to"])]})

        try:
            if selection is None:
                result = agent.structured(self.assistant, "search", context, Search, validate, trace, abort)
            else:
                entry = dict(task="search", raw=selection.model_dump(by_alias=True), usage={})
                trace.append(entry)
                try:
                    result = validate(selection)
                    entry["result"] = asdict(result)
                except Conflict as error:
                    entry["result"] = asdict(error.result)
                    raise
        finally:
            rec.setdefault("retrieval", []).extend(trace)
        if selection is None:
            rec["usage"]["plan"] = trace[-1]["usage"]
        if result.code != "ok":
            raise BadAnswer(f"检索计划无效 ({result.code})")
        clock.mark("plan")
        plan["also"] = []
        if self.profile.expand_queries:
            extra = []
            def expand(x):
                extra.extend(x.words)
                return Result("ok", {})
            trace = []
            try:
                expanded = agent.structured(self.assistant, "expand", context, Alternatives, expand, trace, abort)
            finally:
                rec["retrieval"].extend(trace)
            if expanded.code != "ok":
                raise BadAnswer(f"扩展检索词无效 ({expanded.code})")
            rec["prompts"]["also"] = f"expand-{self.profile.version}"
            rec["usage"]["also"] = trace[-1]["usage"]
            plan["also"] = extra
            clock.mark("also")
        rec["plan"] = {**plan, **{k: plan[k] and plan[k].isoformat() for k in ("from", "to")}}
        _check(abort)
        with self.pool.connection() as conn:
            if self.profile.aliases:
                known = known_as(plan["keywords"], dictionary.load(conn, self.dictionary).entries,
                                 memory.active(conn, (memory.FACT,)) if facts is None else facts)
                plan["also"] = [*plan["also"], *known]
                rec["plan"]["also"] = plan["also"]
            self._scope(conn)
            rec["freshness"] = {s: x and {k: v and v.isoformat() for k, v in x.items()} for s, x in query.freshness_for(conn).items()}
            rec["missing"] = _lacking(conn, plan["from"], plan["to"], t_event, self.ctx.embedder is not None, self.stale)
            rec["local_materials"], rec["found"], rec["found_total"], rec["seen"] = gather(
                conn, self.ctx.embedder, question, plan, t_event, conversation, missing=rec["missing"], fresh=fresh)
        self._uses(rec["found"])
        clock.mark("search")
        _check(abort)

    def _asking(self, question: str, t_event: datetime, history: str, rec: dict, abort: Abort | None, authorized: Callable[[], None]) -> tuple[str, list[why.Matter]] | None:
        """Freeze the directory once. Only an explicit read delivers another page to the local Agent."""
        with self.pool.connection() as conn:
            self._scope(conn)
            directory = why.candidates(conn, rec["conversation"], rec["turn"])
        if any(m.kind == errand.DOC for m, _ in directory):
            self.sources.add(errand.SOURCE)
        given, costs = [], []
        while len(given) < len(directory):
            start = len(given)
            if start:
                authorized()  # An earlier page may have been erased during inference.
            page = directory[start:start + self.profile.why_candidates]
            with self.pool.connection() as conn:
                rows = [f"{i}：{why.show(conn, m, note, t_event)}" for i, (m, note) in enumerate(page, start + 1)]
            while True:
                end = start + len(page)
                remaining = len(directory) - end
                more = bool(remaining) and len(costs) < self.profile.read_steps
                context = dict(question=question, history=history, things="\n".join(rows), remaining=remaining, more=more)
                try:
                    answer, usage = self.assistant.read("why", context, why.which_schema(end, more), abort)
                    break
                except ContextLimit as e:
                    rec.setdefault("why_rejected", []).append(dict(first=start + 1, count=len(page), **e.evidence))
                    if len(page) == 1:
                        raise
                    authorized()
                    # A rejected prefix consumed no read step. Never retry a dispatched request.
                    width = len(page) // 2
                    page, rows = page[:width], rows[:width]
            given.extend(m for m, _ in page)
            costs.append(usage)
            rec["usage"]["why"] = costs if start else usage
            how, picked = why.picked(answer, given, more)
            # No duplicate raw text, identifiers or retained copy of unselected records.
            rec.setdefault("why_pages", []).append(dict(first=start + 1, count=len(page), remaining=remaining,
                                                          chars=len(context["things"]), raw=answer))
            if how != why.NEXT:
                return how, picked
        return None

    def _reasons(self, t_event: datetime, rec: dict, asked: tuple[str, list[why.Matter]] | None) -> why.Opening | None:
        """asked：_asking 认出来的，记成 rec 的 why_of。问到了的，那几件各为什么排在资料最前面，编号接着查到的往下排（rec 的 why），出自哪几行记录记进 found；返回程序写在回答最前面的那一段。没问的、没认出来的：不加，None。"""
        rec["why"], rec["why_of"] = [], None
        if asked is None:
            return None
        how, ms = asked
        rec["prompts"]["why"], rec["why_of"] = why.WHICH_VERSION, {"is": how, "of": [{"kind": m.kind, "id": m.id} for m in ms]}
        if not ms:
            return None
        with self.pool.connection() as conn:
            whys, opening = why.lines(conn, how, ms, t_event)
        n = max((x["n"] for x in rec["found"]), default=0) + 1
        rec["why"] = [n + i for i in range(len(whys))]
        rows = [f"[{i}] {decisions.label(DECISION)}｜{plain(x.text)}" for i, x in zip(rec["why"], whys)]
        rec["local_materials"] = "\n".join([*rows, *([rec["local_materials"]] if rec["found"] else [])])
        rec["found"] = rec["found"] + [{**r, "n": i} for i, x in zip(rec["why"], whys) for r in x.refs]
        rec["found_total"] += sum(len(x.refs) for x in whys)
        self._uses(rec["found"])
        return opening

    def open(self, question: str, t_event: datetime, rec: dict, numbers: list[int], conversation: str) -> str:
        """资料里 numbers 这几条的全文，编号接着往下排，每条最多 OPEN_CHARS 字：消息是整条带前后几条，屏幕片段是那一段屏幕上全部的字，
        一小时、一天的总结是那段时间里和问题最对得上的那些。
        用到的记录记进 rec["found"]，打开了的编号记进 rec["opened"]。全文范围与检索范围取交集，缺失、越界的编号返回给 Agent。"""
        plan, lines, new, opened, had, n = rec["plan"], [], [], [], {(x["kind"], x["seq"], x["t"]) for x in rec["found"]}, max((x["n"] for x in rec["found"]), default=0)
        low, high = (datetime.fromisoformat(plan[k]) if plan[k] else None for k in ("from", "to"))
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")         # 投影器同时在重写这几条时，前后几次读到的也是一样的
            self._scope(conn)
            weights = query.rarity(conn, word_weights(question, plan))
            for i in numbers:
                refs = [x for x in rec["found"] if x["n"] == i]
                if not refs:
                    lines.append(f"[{i}] not_found")
                    continue
                kind, at = refs[0]["kind"], datetime.fromisoformat(refs[0]["t"])
                if kind in (HOUR, DAY):
                    left: list[str] = []
                    end = self._end(kind, at)
                    start, stop = max(at, low or at), min(end, high or end)
                    if start >= stop:
                        lines.append(f"[{i}] out_of_range")
                        continue
                    text, used, *_ = gather(conn, self.ctx.embedder, question, {**plan, "from": start, "to": stop},
                                            t_event, conversation, after=n, missing=left)
                    if not used:
                        lines.append(f"[{i}] unavailable")
                        continue
                    opened.append(i)
                    lines += [text, *(f"（{x}）" for x in left if x not in rec["missing"])]
                    n, new = max((x["n"] for x in used), default=n), new + used
                    continue
                docs = conn.execute(                    # 长的分几截存着，后一截的开头和前一截的末尾是同样的字：只接没有的
                    "SELECT source_id, ext_id, record_seq AS seq, t_event, title, string_agg(CASE WHEN seg = 0 THEN body ELSE substr(body, %s) END, '' ORDER BY seg) AS body"
                    " FROM search_docs WHERE kind = %s AND record_seq = ANY(%s) GROUP BY 1, 2, 3, 4, 5 ORDER BY t_event",
                    (cjk.SEGMENT_OVERLAP + 1, SEGMENT if kind == DESCRIPTION else kind, [x["seq"] for x in refs])).fetchall()
                if not docs:
                    lines.append(f"[{i}] unavailable")
                    continue
                fits = [query.best_part(_said(x)[1], weights, OPEN_CHARS) for x in docs]
                k = max(range(len(docs)), key=lambda k: fits[k][0])            # 一行里有几条的，打开最对得上的那条
                x, body = docs[k], fits[k][1]
                if kind == MESSAGE:
                    near, room, shown = _near(conn, x["source_id"], x["ext_id"], x["t_event"]), OPEN_CHARS - len(body), {y["seq"] for y in refs}
                    near = [y for y in near if (low is None or y["t_event"] >= low) and (high is None or y["t_event"] < high)]
                    here = next((j for j, y in enumerate(near) if y["seq"] == x["seq"]), None)
                    if here is None:
                        lines.append(f"[{i}] unavailable")
                        continue
                    rows = {here: (x, body)}
                    for j in sorted(set(range(len(near))) - {here}, key=lambda j: (near[j]["seq"] not in shown, abs(j - here))):       # 那一行里的先装，再装前后的
                        if room < SAID_CHARS:
                            break
                        rows[j] = near[j], query.best_part(_said(near[j])[1], weights, room)[1]
                        room -= len(rows[j][1])
                    rows = [rows[j] for j in sorted(rows)]
                    lines.append(f"[{n + 1}] {plain(_talk_line(rows, t_event))}")
                    new += [{"kind": MESSAGE, "seq": y["seq"], "t": y["t_event"].isoformat(), "n": n + 1} for y, _ in rows]
                else:
                    e = conn.execute("SELECT t_start, t_end, data FROM events WHERE type = 'calendar' AND record_seq = %s", (x["seq"],)).fetchone() if kind == "calendar.event" else None
                    head = _calendar_head(e, t_event) if e else f"{_hm(x['t_event'], t_event)} {'屏幕' if kind in (SEGMENT, DESCRIPTION) else LABELS.get(kind, kind)}"
                    lines.append(f"[{n + 1}] {head}｜{plain(f"{x['title'] or ''}：{body}")}")
                n += 1
                opened.append(i)
        new = [x for x in new if (x["kind"], x["seq"], x["t"]) not in had]
        self._uses(new)
        rec.update(found=rec["found"] + new, found_total=rec["found_total"] + len(new))
        if opened:
            rec["opened"] = opened
        return "\n".join(lines) or "（那几条没有别的字了，就是上面写的那些）"

    @staticmethod
    def _end(kind: str, at: datetime) -> datetime:
        """从 at 起的那一小时、那一天的总结到什么时候为止：一天是这台 Mac 的零点到零点，改钟的那天是 23、25 个小时。"""
        return at + timedelta(hours=1) if kind == HOUR else (at.astimezone(when.zone(when.local_zone())) + timedelta(days=1)).astimezone(timezone.utc)

    def _written(self, context: dict, step: str, sch: dict, rec: dict, clock: _Clock, abort: Abort | None, opening: why.Opening | None) -> Generator[dict, None, dict]:
        """问一次本机回答，answer 写到哪儿吐到哪儿（delta），程序写的那一段（opening）在它前面；要打开看全文的那一次一个字不吐（open 写在 answer 前面）。返回写完的。"""
        said, usage = "", {}
        for ans in self.assistant.stream("answer", context, sch, usage, abort):
            _check(abort)
            now = ans.get("answer", "").strip()
            if opening and "answer" in ans:
                now = opening.before(now, ans["other"])
            if now != said and not to_open(ans):
                if not said:
                    clock.mark("first_token")
                if not rec.get("receipt_first"):
                    yield {"type": "delta", "text": now[len(said):]}
                said = now
        rec["usage"][step], rec["models"]["local"] = usage, usage["model"]
        clock.mark(step)
        return ans

    def here(self, local: Callable[..., dict], question: str, t_event: datetime, rec: dict, conversation: str,
             clock: _Clock | None = None, abort: Abort | None = None, opening: why.Opening | None = None) -> Generator[dict, None, str]:
        """只在本机答，边写边吐（delta），返回全文。local 是 _prepare 给的提示词。它说资料里只有半截、要打开看哪几条的：拿来全文再问一次，
        这一次不许再开。模型的回答按原样返回。
        opening：他问秘书自己为什么的，程序写在最前面的那一段；那里写着的提醒记进 displayed（编号，按展示顺序）。"""
        clock, context = clock or _Clock(), local()
        ans = yield from self._written(context, "local", LOCAL_WHY_SCHEMA if opening else LOCAL_SCHEMA, rec, clock, abort, opening)
        rec["prompts"]["local"] = LOCAL_VERSION
        if numbers := to_open(ans):
            opened = self.open(question, t_event, rec, numbers, conversation)
            rec["local_materials"] += f"\n{OPENED}\n{opened}"
            clock.mark("open")
            _check(abort)
            context = local(opened=opened)
            ans = yield from self._written(context, "opened", LOCAL_WHY_OPENED_SCHEMA if opening else LOCAL_OPENED_SCHEMA, rec, clock, abort, opening)
        rec["local_raw"] = ans["answer"]
        rec["points"] = ans["points"]
        answer = ans["answer"].strip() if opening else check_local(ans)
        rec["list"] = ans["list"]
        if opening:
            rec["displayed"] = opening.reminders
            return opening.before(answer, ans["other"])
        return answer

    def _listing(self, rec: dict, due: list, answer: str, abort: Abort | None) -> str | None:
        """Repair only the reference list. No replay of the answer, tools or writes."""
        for attempt in range(self.profile.retries + 1):
            try:
                return listing(rec, due, answer)
            except Conflict as e:
                error = _feedback(rec, e, rec["list"])
                if attempt == self.profile.retries:
                    break
            _check(abort)
            context = {"question": rec["question"], "answer": answer,
                       "reminders": {n: line for n, (_, line, *_rest) in enumerate(due, 1)}}
            try:
                out, usage = self.assistant.read("listing", {"selection": context, "feedback": error},
                                                 schema(list=_NUMBERS), abort)
            except (BadAnswer, ContextLimit, ModelUnavailable) as e:
                _check(abort)
                rec["selection_errors"][-1]["recovery_error"] = type(e).__name__
                break
            _check(abort)
            rec["usage"][f"list_retry_{attempt + 1}"] = usage
            rec["list"] = out.get("list")
        rec.pop("list")
        return "\n\n" * bool(answer) + "提醒编号无效，这次没有附上提醒清单。"

    def look(self, question: str, t_event: datetime, rec: dict, clock: _Clock | None = None, *,
             done: list[dict] = (), abort: Abort | None = None,
             facts: list[dict] | None = None, conversation: str | None = None, fresh: looked.Fresh | None = None) -> dict:
        """search 的两步，再加第三步：挑出并压缩资料、改写提问、列出实体（给了 facts：记着的关于你的事，顺带挑出用得上的编号）。
        返回第三步的回答，资料后面接着没查全的地方（rec["missing"]）。什么都不发的，照抄了多少原文只记下来（rec["copied"]）。入口的心跳看检查清单时用它（fresh：只看还没给它看过的）。"""
        clock = clock or _Clock()
        self.search(question, t_event, rec, clock, done=done, abort=abort, conversation=conversation, fresh=fresh)
        prep = self._pick(question, t_event, rec, clock, rec["local_materials"], rec["seen"], done, facts, abort)
        return {**prep, "materials": prep["materials"] + rec["missing"]}

    def _rewrite(self, question: str, t_event: datetime, rec: dict, clock: _Clock, done: list[dict], facts: list[dict], here: consent.Round,
                 since: int, abort: Abort | None) -> tuple[dict, set[consent.Source]]:
        """要发云端的一轮的第三步。写出来的就是要发的，所以只给它看此刻能发的（consent.carried，照出处算，不靠模型认）：
          历史  只给 usable 的（recent），第几轮记进 rec["shown"]
          资料  有一处不能发、有一类没开着的去掉，去掉的几条记进 withheld；认出的名字（seen）也只列看得到的资料里有的
          关于他的事  出处里有一处不能发的不给（left）。有一类没开着的：给它看一遍，用得上的，这一轮就算认出了那几类（_decide）；
                有用不上的，不给它看，重写一遍
        没查全的地方（missing）接在挑出的资料后面。里面的日子是定查什么那一步定的，它看着前面几轮：有一轮不能发，就只说一句没查全（LACKING）。
        返回（第三步的回答，另带 left；给它看过的资料、记着的事，和它们的出处）。"""
        with self.pool.connection() as conn:
            grants = consent.sendable(conn, rec["unread"])
            of = consent.found_in(conn, rec["found"])
            hits = consent.carried(conn, of, here)
            said = consent.carried(conn, {e["id"]: consent.told_in(e) for e in facts}, here)
            past = recent(conn, done, grants, self.history_limit, here)
        rec["shown"] = [p["turn"] for p in past]
        rec["withheld"] = sorted({x["n"] for x in rec["found"] if consent.shut(hits[consent.at(x)], grants)})
        materials = "\n".join(x for x in rec["local_materials"].split("\n") if not x.startswith(tuple(f"[{n}] " for n in rec["withheld"]))) or "（没有查到）"
        names, seen = [x for x in rec["seen"] if key(x) in key(materials)], [x for x in rec["found"] if x["n"] not in rec["withheld"]]
        shown = [e for e in facts if said[e["id"]] is not None]
        prep = self._pick(question, t_event, rec, clock, materials, names, past, shown, abort)
        if idle := [e for e in shown if consent.shut(said[e["id"]], grants) and e["id"] not in prep["facts"]]:
            shown = [e for e in shown if e not in idle]
            prep = self._pick(question, t_event, rec, clock, materials, names, past, shown, abort)
        lacking = rec["missing"] if rec["shown"] == rec["history"] else [LACKING] if rec["missing"] else []
        return ({**prep, "materials": prep["materials"] + lacking, "left": [e["id"] for e in facts if said[e["id"]] is None]},
                {*(consent.Used(*consent.at(x), since) for x in seen), *(s for x in seen for s in of[consent.at(x)]), *consent.recalled(shown, since)})

    def _pick(self, question: str, t_event: datetime, rec: dict, clock: _Clock, materials: str, seen: list[str], done: list[dict], facts: list[dict] | None,
              abort: Abort | None) -> dict:
        """第三步：看 materials、里面认出的名字（seen）、前几轮（done）、记着的事（facts），写出要发的资料、改写的问题，列出实体。要发出去的照抄了一大段原文：抛 Copied。"""
        rec["prompts"]["prepare"] = PREPARE_FACTS_VERSION if facts else PREPARE_VERSION
        now, history = _now(t_event), _history(done, limit=self.history_limit)
        # 4. 挑出并压缩资料、改写提问、列出实体（屏幕上认出的专有名词列给它判断）
        context = dict(
            now=now, history=history, question=question, materials=materials,
            seen=plain("、".join(seen[:SEEN])) or "（没有）", types="、".join(ENTITY_TYPES),
            facts="\n".join(f"{e['id']}：{plain(e['line'])}" for e in facts or []))
        visible = {e["id"] for e in facts or []}
        error = ""
        for attempt in range(self.profile.retries + 1):
            _check(abort)
            ans, usage = self.assistant.read("prepare:facts" if facts else "prepare", {**context, "feedback": error},
                                             PREPARE_FACTS_SCHEMA if facts else PREPARE_SCHEMA, abort)
            try:
                prep = check_prepare(ans, visible)
            except Conflict as e:
                error = _feedback(rec, e, ans["facts"])
                rec["usage"][f"prepare_rejected_{len(rec['selection_errors'])}"] = usage
                if attempt == self.profile.retries:
                    raise Refused("资料准备引用了未展示的记忆编号，未发往云端") from e
            else:
                rec["usage"]["prepare"] = usage
                break
        rec.update(rewritten=prep["question"], picked=prep["materials"], entities=prep["entities"])
        rec["copied"] = copied(prep["materials"], rec["local_materials"])
        rec["copied_question"] = copied([prep["question"]], rec["local_materials"], question)
        clock.mark("prepare")
        if self.sends and rec["copied"] >= COPY_CHARS:
            raise Copied(f"挑出的资料照抄了原文（连续 {rec['copied']} 个字相同，上限 {COPY_CHARS}）")
        if self.sends and rec["copied_question"] >= COPY_CHARS:
            raise Copied(f"改写的问题照抄了原文（他原话里没有的连续 {rec['copied_question']} 个字和原文相同，上限 {COPY_CHARS}）")
        _check(abort)
        return prep

    def _heed(self, question: str, rec: dict, clock: _Clock, restrict: Callable[[Privacy], None],
              abort: Abort | None = None) -> None:
        """A single decision for the instruction. Material can only restrict its own source."""
        try:
            decision = (sensitive.assess(self.assistant, question, abort) if question.strip() else
                        Privacy(source=1, action="local", target="source", topics=[]))
        except NotPermitted:             # 没问模型，不是没认出来：还算没认过（_unheeded），开着的授权不动
            raise
        except (BadAnswer, ContextLimit, ModelUnavailable):
            # A later automatic retry can finish the turn audit but cannot undo the hold.
            decision = Privacy.unresolved()
            rec.update(stay="scope", privacy_check={**decision.model_dump(), "unavailable": True})
            restrict(decision)
            raise
        rec["privacy_check"] = decision.model_dump()
        if decision.private:
            rec["stay"] = {"pause": "now", "review": "scope", "local": "source"}[decision.action]
        if decision.target == "cloud":
            restrict(decision)
        rec["prompts"], rec["heeded"] = {**rec.get("prompts", {}), "hush": sensitive.HUSH_VERSION}, True
        clock.mark("hush")

    def _restrict(self, rec: dict, decision: Privacy, *, said_ms: int,
                  gone: Callable | None = None, previous: int | None = None) -> None:
        topics = [k for k in decision.topics or sensitive.TOPICS if k not in rec.get("suspended", ())]
        if not topics:
            return
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            if gone:
                try:
                    authority.device(conn, self.device_id)
                except Conflict as denied:
                    raise AccessDenied(denied.result.code) from None
                if gone(conn):
                    raise Erased(rec["conversation"])
            if previous is not None and not conn.execute(
                    "SELECT 1 FROM records WHERE seq=%s AND erased_by IS NULL", (previous,)).fetchone():
                return
            stopped = consent.pause(conn, self.ctx.blobs, self.max_batch_bytes,
                                    {"by": "talk", "conversation_id": rec["conversation"], "turn": rec["turn"]},
                                    said_ms, topics=topics, review=decision.action == "review")
        if stopped:
            rec["paused"] = stopped

    def _unheeded(self, conversation: str, turn: int) -> list[tuple[dict, bool]]:
        """要发云端以前得补认的几轮（总账里的行）：别的每一轮，不管多早、在哪个对话，他说没说别往外发还没认过的（heeded：入口重启、本机模型出错、他按了停、
        那时候还没有这一步）。认过的写进总账，以后不再问。没配云端的什么都不发，不用补。
        True 的是非认出来不可的：这个对话里在这一轮以前的，别的对话里在此刻开着的授权打开以后说的（他可能叫停了）。"""
        if not self.sends:
            return []
        with self.pool.connection() as conn:
            opened = min((x["changed_ms"] for x in consent.now(conn).values() if x["send"] is True), default=None)
            rows = conn.execute(_turns_sql(True) + " AND r.payload->'heeded' IS NULL AND r.ext_id <> %s ORDER BY r.seq", (SOURCE, TURN, DEVICE, f"{conversation}/{turn}")).fetchall()
        return [(r, r["payload"]["turn"] < turn if r["payload"]["conversation"] == conversation else opened is not None and r["t_event"].timestamp() * 1000 > opened) for r in rows]

    def _catch_up(self, conversation: str, turn: int, abort: Abort | None) -> None:
        """补认 _unheeded 的几轮，认的结果写成那一轮的新版本。连不上本机模型的照常抛：正在办的这一轮出错，什么都不发。回答不成样子的，非认出来不可的也抛；
        别的先放着，还是没认过：当他说了别往外说，照拿去和要发的比（kept.py）。一句认不成，不能让别的对话都发不了。"""
        for r, must in self._unheeded(conversation, turn):
            p = {**r["payload"]}
            message = inputs.prior(p)
            if message.references and not p.get("stay"):
                message.stamp(p)
            try:
                self._heed(message.user, p, _Clock(), partial(self._restrict, p, said_ms=ledger.ms(r["t_event"]), previous=r["seq"]), abort)
            except (BadAnswer, ContextLimit):
                if must:
                    raise
                continue
            ext_id = f"{p['conversation']}/{p['turn']}"
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
                try:
                    now = self._current(conn, ext_id)
                except Erased:                       # 认的时候彻底删了
                    continue
                self._append(conn, ext_id, now["t_event"], {**now["payload"], **{k: p[k] for k in ("stay", "paused", "prompts", "heeded", "privacy_check") if k in p}}, None, None)

    def _asked_before(self, conn: Connection, rows: list[dict], sendable: list[dict], here: consent.Round) -> list[dict]:
        """要发云端的一轮，定查什么的那两步看的前几轮（rows：以前的每一轮；sendable：里面来源都获准发给云端的，_open_rounds）。搜到什么、问的是哪段时间都跟着它们走，所以只给看说得出去的：
        本机的回答出处里有一处不能发的（consent.answered），只给看他问的，不给看回答；stay 的那几轮整个不给看。"""
        if not self.history_limit:
            return []
        last = sendable[-self.history_limit:]
        grants = consent.sendable(conn, [])
        last = [p for p in last if not p.get("stay") and consent.preloadable(p, grants)]
        held = consent.held(conn, {p["turn"]: consent.answered(conn, rows, p) for p in last if p.get("answered_by") == "local"}, here)
        return [{**p, "answered_by": None} if p["turn"] in held else p for p in last]

    def _prepare(self, conversation: str, turn: int, question: str, rec: dict, clock: _Clock, t_event: datetime, since: int,
                 last: kept.Look, abort: Abort | None = None,
                 app=None, run=None, message: inputs.Message | None = None) -> Generator[dict, None, tuple[Callable[..., str], why.Opening | None, Dictionary | None]]:
        """查资料、本地模型、换代号、最后一查、认他本人的私事（rec["sensitive"]），一路把结果记进 rec，要发的那一份是 rec["outgoing"]；吐出阶段事件，
        最后返回（只在本机答时给本地模型的提示词：一个函数，给它打开看的全文 opened 就是第二次问的；他问秘书自己为什么的，程序写在回答最前面的那一段；换代号用的词典）。没配云端、
        没认就不发的（rec["stay"]，问秘书自己为什么的也是）、挑资料时照抄了原文的（rec["refused"]）：没有要发的，也没有词典。since：这一轮开始时总账写到哪一行。last：别往外说的一查（kept.py）。"""
        # 1. 这个对话前几轮的历史和代号对照（从总账读，不等投影器）。代号对照取前几轮的并集：没跑到那一步的（入口补写的中断记录）是空的
        with self.pool.connection() as conn:
            before = [p for p in turns(conn, conversation) if p["turn"] < turn]
            if any(p.get("stay") == "now" for p in before):         # 他在这个对话里说过别往外发：后面说的是不是那件事，程序认不出
                rec.setdefault("stay", "here")
            done, sendable = self._open_rounds(conn, before)
            if self.sends and not self._may_send(conn, []):
                rec.setdefault("stay", "disclosure")
            sends, here = self.sends and "stay" not in rec, (conversation, turn)
            facts, _ = memory.for_turn(conn)
            if sends:
                asked, said = self._asked_before(conn, before, sendable, here), consent.carried(conn, {e["id"]: consent.told_in(e) for e in facts}, here)
        book = codebook(before)
        rec["codes"], rec["history"] = book.codes, [p["turn"] for p in done[-self.history_limit:]] if self.history_limit else []
        clock.mark("history")
        look = {"done": asked, "facts": [e for e in facts if said[e["id"]] is not None]} if sends else {"done": done}
        from .secretary.turn import Turn
        caller = Turn(self, rec, t_event, clock, since, look, abort, app=app, run=run)
        result, explanation = caller.execute()
        if rec.get("retrieval"):
            yield {"type": "stage", "stage": "search", "t_ms": _ms()}
        sends = sends and "stay" not in rec
        opening = self._reasons(t_event, rec, explanation)
        receipt, selection, noted_in = result.receipt, result.selection, result.sources

        def selected(entries):
            return entries if selection is None else [e for e in entries if e["id"] in selection]

        if sends and not receipt:           # 什么都不发的：不用挑资料、改写、列实体
            with self.pool.connection() as conn:
                may = self._may_send(conn, behind(before, rec, "shown"))
            if rec["why"]:
                rec["stay"] = "why"
            elif not may:
                rec["stay"] = "disclosure"
            else:
                try:
                    prep, seen = self._rewrite(question, t_event, rec, clock, sendable, selected(facts), here, since, abort)
                except Refused as e:
                    rec["refused"] = str(e)
        # 显示本轮的已核验结果、追问和已暂停的授权。
        if result.targets:
            rec["receipt_targets"] = result.targets
            if not receipt:
                rec["receipt_first"] = True
        if result.itemized:
            rec["itemized"] = result.itemized
        if receipt:
            rec["receipt"] = receipt
        if result.ask:
            rec["ask"] = result.ask
        paused = rec.get("paused") and f"- 因为这句话，{sensitive.paused(rec['paused'], '他')}。"
        rec["local_note"] = "\n".join(filter(None, (result.text, paused))) or None
        rec["note_from"] = consent.pack(noted_in)
        clock.mark("note")
        _check(abort)
        # 记住的事按这一刻的（这一轮刚记下的也在）：挑出的关于你、全部习惯，values 没填的不发
        # 本地回答只展开已交付的工作页、指定编号和已核验的操作结果。脱敏仍检查完整词典。
        with self.pool.connection() as conn:
            facts, habits = memory.for_turn(conn)
            known = [*memory.facts(conn), *memory.habits(conn)]
            facts, habits = selected(facts), selected(habits)
            local_entries = selected(known)
            mine, his = ([e for e in local_entries if e["kind"] == k] for k in (memory.FACT, memory.HABIT))
            due = [] if receipt or selection == set() else corrections.reminders(conn, t_event, ids=selection)
            # Until a newly learned line has a valid value map, even the
            # current user message can contain its unredacted private values.
            if any(e.get("values") is None and e["origin"].get("conversation_id") == conversation
                   and e["origin"].get("turn") == turn for e in known):
                rec["stay"] = "past"
            if sends and "refused" not in rec and "stay" not in rec:
                grants = consent.sendable(conn, rec["unread"])
                ways = consent.carried(conn, {e["id"]: consent.told_in(e) for e in habits}, here)
                if consent.carried(conn, {"note": noted_in}, here)["note"] is None:      # 备注里引着的话根本不能发：这一轮也只在本机答
                    rec["stay"] = "past"
        if receipt:
            # No answer model can override this result. Still classify a public
            # origin locally so later turns can distinguish it from a private one.
            rec["reminders"] = []
            rec["memory"] = {"facts": [], "habits": [], "read": {}}
            if not self.sends:
                rec["no_cloud"] = True
            elif sends and "stay" not in rec:
                data = user_message(question, [], rec["local_note"])
                items, rec["usage"]["sensitive"] = sensitive.classify(
                    self.assistant, [{"content": data}], abort, originals=[question, rec["local_note"] or ""])
                rec["sensitive"] = {"prompt": sensitive.VERSION, "items": items,
                                    "found": sorted({x["topic"] for x in items if x["his"]}),
                                    "action": "local", "ask": [], "wait": [], "rules": {}, "wait_why": None}
            return None, None, None
        his = memory.for_model(his)
        rec["reminders"], read = due, {e["id"]: e["seq"] for e in [*mine, *his]}
        local = partial(answer_context, t_event, _history(done, True, self.history_limit), question, given(rec), [e["line"] for e in mine],
                        [memory.told(e) for e in his], rec["local_note"], str(rec["plan"]), [line for _, line, *_ in due], opening=opening)
        if not sends or "refused" in rec or "stay" in rec or alone(rec):
            rec["memory"] = {"facts": [e["id"] for e in mine], "habits": [e["id"] for e in his], "read": read}
            if not self.sends:
                rec["no_cloud"] = True
            return local, opening, None
        picked = [e for e in facts if e["id"] in prep["facts"]]
        held_ways = [e for e in habits if consent.shut(ways[e["id"]], grants)]           # 出自扣下的那几处的习惯：不带
        habits = [e for e in habits if e not in held_ways]
        rec["memory"] = {"facts": [e["id"] for e in picked], "habits": [e["id"] for e in habits], "left": prep["left"] + [e["id"] for e in held_ways],
                         "read": read}
        rec["from"] = consent.pack({*seen, *noted_in, *consent.recalled([*picked, *habits], since)})

        yield {"type": "stage", "stage": "pseudonymize", "t_ms": _ms()}
        note_text = result.external if result.external is not None else result.text
        to_say = "\n".join(filter(None, (note_text, paused, rec["withheld"] and LEFT.format(n=len(rec["withheld"])))))
        try:
            words = self._outbound(rec, clock, t_event, since, last, abort, book, before, sendable, question, prep, known, picked, habits, to_say)
        except UnmaskedCredential:
            rec["stay"] = "credential"
            return local, opening, None
        return local, opening, words

    def _outbound(self, rec, clock, t_event, since, last, abort, book, before, sendable, question, prep, known, picked, habits, to_say):
        """Use only the selected evidence and authorized history for the candidate request."""
        turn, here = rec["turn"], (rec["conversation"], rec["turn"])
        rec["prompts"].update(scan=SCAN_VERSION, words=WORDS_VERSION)
        # 5. 换成代号（历史也再换一遍：规则可能刚补上）。备忘里的同音写法换成词典里那个名字的代号。记过的事里的值都交给它，不在用的也算
        with self.pool.connection() as conn:
            words, told = dictionary.load(conn, self.dictionary), memory.values(conn)
            alike = heard(conn, words, rec["found"])
        p = Pseudonymizer(book, words, turn, named(prep["entities"]), rec["seen"], alike, told)
        for said in (question, *heard_here(before), rec["local_materials"], *(e["line"] for e in known)):          # 这个对话里、查到的资料里、记着的事里写明的密码：抄进改写的问题只剩那一串，也删
            p.recall(said)
        hour = f"{t_event:%Y-%m-%d %H} 点"
        messages = [{"role": "system", "content": runtime.profile_for(self.cloud.model if self.cloud else None).cloud_system.format(now=hour)}]
        with self.pool.connection() as conn:
            past = recent(conn, sendable, consent.sendable(conn, rec["unread"]), CLOUD_HISTORY, here)
        rec["shown"] = sorted({*rec["shown"], *(q["turn"] for q in past)})
        p.notice([*(x for q in past for x in (q["outgoing"]["messages"][-1]["content"], q["answer_raw"])), prep["question"], *prep["materials"], to_say,
                  *(e["line"] for e in [*picked, *habits])])
        for q in past:
            prior = p.apply(q["answer_raw"], coded=True)
            if q.get("receipt_first"):
                prior = receipts.REFERENCE + "\n" + receipts.quote(prior)
            messages += [{"role": "user", "content": p.apply(q["outgoing"]["messages"][-1]["content"], coded=True)},
                         {"role": "assistant", "content": prior}]
        wrote = p.apply(to_say) if to_say else None
        messages.append({"role": "user", "content": user_message(
            p.apply(prep["question"]), [p.apply(m) for m in prep["materials"]], wrote,
            [p.apply(e["line"]) for e in picked], [p.apply(memory.told(e)) for e in habits])})
        clock.mark("pseudonymize")
        # 6. 发出前最后一查：每一条都查，系统提示词和历史也查
        with self.pool.connection() as conn:
            others = known_codes(conn)
        messages, history = fitted(checked(p, messages, others), [q["turn"] for q in past])
        clock.mark("check")
        _check(abort)
        # 7. 发出前再看一遍：本地模型只看这一轮要发的那一段，列出还剩的名字、号码，列的换成代号
        messages, rec["scan"], rec["usage"]["scan"] = rescanned(self.assistant, p, messages, others, abort)
        messages, history = fitted(messages, history)            # 换上去的代号可能比原文长
        rec["guessed"] = [{"type": cat, "text": v} for cat, v in p.guessed]
        rec.update(removed=p.removed, caught=p.caught)
        clock.mark("scan")
        _check(abort)
        # 8. 认他本人的私事（sensitive.py）：本地模型看这一轮新加的那条，再照这一刻的授权定这一轮发不发，历史也照它再筛一遍
        items, rec["usage"]["sensitive"] = sensitive.classify(self.assistant, messages, abort, originals=[
            *originals(rec), *(e["line"] for e in [*picked, *habits])])
        rec["models"]["local"] = rec["usage"]["sensitive"][-1]["model"]
        noted = {q["turn"]: q["outgoing"]["note_lines"][-1] for q in past}
        rec["outgoing"] = {"model": self.cloud.model if self.cloud else None, "messages": messages, "history": history,
                           "note_lines": [0, *(x for n in history for x in (noted[n], 0)), len(wrote.split("\n")) if wrote else 0]}
        with self.pool.connection() as conn:
            self._decide(conn, here, rec, items, since)
        clock.mark("sensitive")
        # 9. 别往外说的一查：里面说没说到他说过别往外说的事。要先问他发不发的也查：点了也发不出去的，不拿去问他
        if "outgoing" in rec and (rec["sensitive"]["action"] == "cloud" or rec["sensitive"]["ask"]):
            _check(abort)
            self._looked(rec, last, last.at(rec["outgoing"]["messages"], rec["codes"]))
            clock.mark("kept")
        return words

    def _looked(self, rec: dict, last: kept.Look, clear: bool) -> bool:
        """别往外说的一查的结果（clear：没说到）记进 rec。说到了：这一轮只在本机答（stay kept），要发的那一份丢掉。返回能不能发。"""
        rec["kept"] = last.note()
        if last.usage:
            rec["usage"]["kept"] = last.usage
        if not clear:
            rec["stay"] = "kept"
            del rec["outgoing"]
            rec.pop("sensitive", None)
        return clear

    def _decide(self, conn: Connection, here: consent.Round, rec: dict, items: list[dict], since: int) -> bool:
        """照这一刻的授权定这一轮发不发（rec["sensitive"]），要发的那一份里的历史也照它筛（rec["outgoing"]）。返回发不发。
        认出的除了模型、程序在这一轮的话里认的，还有出处带着的、这一刻没开着的那几类（what 是 PAST）。出处里有一处写的时候还能发、这一会儿
        不能了：彻底删了的，停下（Erased）；他说了别往外发的（stay past）、用到的来源没获准发给云端的（stay disclosure），这一轮也只在本机答，要发的那一份丢掉。"""
        rows = turns(conn, here[0])
        grants, sources = consent.sendable(conn, rec["unread"]), consent.origin(conn, rows, rec, since)
        if consent.gone(conn, sources):
            raise Erased(f"{here[0]}/{here[1]}")
        past = consent.carried(conn, {0: sources}, here)[0]
        if past is None or not self._may_send(conn, behind(rows, rec, "shown")):
            rec["stay"] = "past" if past is None else "disclosure"
            del rec["outgoing"]
            rec.pop("sensitive", None)
            return False
        his = {x["topic"] for x in items if x["his"]}
        items = items + [{"what": sensitive.PAST, "topic": k, "his": True} for k in past if k not in his and consent.shut([k], grants)]
        rec["sensitive"] = {"prompt": sensitive.VERSION, "items": items, **sensitive.decide(items, grants)}
        rec["outgoing"] = cleared(conn, here[0], rec["outgoing"], [*rec["sensitive"]["found"], *past], grants, here)
        return rec["sensitive"]["action"] == "cloud"

    def _send_off(self, here: consent.Round, ext_id: str, t_event: datetime, rec: dict, words: Dictionary, gone: Callable | None, since: int, last: kept.Look) -> bool:
        """写下 sent 这一版，写完紧接着就发。同一个事务里（拿着收件的锁，改授权的、判名字的也拿它）再定一遍：
          换代号用的词典（words）和这一刻的不一样了：照这一刻的再过一遍最后一查（_masked，不拿着锁），字变了，说没说到别往外说的事也再查一遍，从头来
          照这一刻的授权不能发了；查完以后他又说了一句别往外说的（last.later）：什么都不写，返回 False"""
        while True:
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
                if dictionary.load(conn, self.dictionary) == words:
                    if not self._decide(conn, here, rec, rec["sensitive"]["items"], since):
                        return False
                    if last.later(conn):
                        return self._looked(rec, last, False)
                    rec.update(status="sent", cloud_called=True)
                    if self._append(conn, ext_id, t_event, rec, gone, since) is None:
                        raise Erased(ext_id)
                    return True
            fresh, words = self._masked(here[0], rec, "outgoing")
            rec.update(fresh)
            if not self._looked(rec, last, last.at(rec["outgoing"]["messages"], rec["codes"])):
                return False

    def preview(self, conversation: str | None, question: str) -> tuple[list[dict], dict]:
        """走到发出前为止：（将要发给云端的消息，认出的私事和这一轮发不发：rec["sensitive"]）。不发、不写总账。照抄了原文、不会发的：抛 Copied；
        他这句话里说了别往外发的、里面说到他说过别往外说的事的：抛 Refused。"""
        conversation = conversation or new_conversation()
        with self.pool.connection() as conn:
            turn = next_turn(conn, conversation)
            since = erase.ledger_top(conn)
        rec, clock = {"conversation": conversation, "turn": turn, "question": question, "models": {}, "usage": {}, "unread": []}, _Clock()      # 不写总账，所以也不读回那两个文件
        self._heed(inputs.read(question).user, rec, clock, lambda decision: None)
        for r, _ in self._unheeded(conversation, turn):
            p = {**r["payload"]}
            self._heed(inputs.prior(p).user, p, _Clock(), lambda decision: None)
            if p["conversation"] == conversation and p.get("stay") == "now":
                rec.setdefault("stay", "here")
        steps = self._prepare(conversation, turn, question, rec, clock, self.now(), since, kept.Look(self.pool, self.assistant, here=(conversation, turn)))
        while True:
            try:
                next(steps)
            except StopIteration:
                if "refused" in rec:
                    raise Copied(rec["refused"])
                if "stay" in rec:
                    raise Refused(f"{sensitive.STAY[rec['stay']]}：这一轮只在本机答，什么都不发")
                return rec["outgoing"]["messages"], rec["sensitive"]

    def _supplement(self, rec, candidate, abort):
        """An Agent may select a completed independent answer. It cannot edit the receipt."""
        trace = []
        data = dict(instruction=inputs.prior(rec).user, receipt=rec["local_note"], candidate=candidate)
        try:
            result = agent.structured(self.assistant, "supplement", data, Supplement,
                                        lambda choice: Result("selected" if choice.publish else "rejected", {}),
                                        trace, abort)
            published, reason = result.code == "selected", result.code
        except (BadAnswer, ContextLimit, ModelUnavailable):
            published, reason = False, "unavailable"
        rec["supplement_review"] = dict(published=published, reason=reason)
        rec["usage"]["supplement"] = [e["usage"] for e in trace]
        return receipts.quote(candidate) if published else "未能核对附加答复。"

    def _stream(self, rec: dict, raw: list[str], answer: list[str], state: dict, clock: _Clock, abort: Abort | None,
                last: kept.Look, *, recheck: Callable[[], bool] | None = None) -> Iterator[dict]:
        """10. 把写进总账的那一版（rec 的 outgoing）发给云端，回答边生成边传回；11. 边收边换回真名（只换发出去过的代号，链接里的不换）。答完记进 rec。
        全部的云端请求都从这里走：发的每一条都要查过说没说到别往外说的事（last）。"""
        messages = rec["outgoing"]["messages"]
        assert last.covers(messages, rec["codes"]), "要发的里面有一条没查过说没说到他说过别往外说的事"
        back, usage = Restorer(Codebook(rec["codes"]), codes_in(m["content"] for m in messages if m["role"] != "system")), {}          # 系统提示词里举例的代号不算发出去过
        prefix = _items(rec) + "\n\n" if rec.get("receipt_first") else ""
        if recheck:
            if not recheck():
                return
        else:
            with self.pool.connection() as conn:
                if not self._may_send(conn, behind(turns(conn, rec["conversation"]), rec, "shown")):
                    raise AccessDenied("外发授权已变化，本次没有发送。")
        if not recheck and self.assistant.guard:
            # The signed caller may have revoked a topic while the stage event
            # was being delivered. The outgoing topics include retained history.
            with self.pool.connection() as conn:
                grants = consent.sendable(conn, rec["unread"])
                if consent.shut(rec["outgoing"]["topics"], grants) or last.later(conn):
                    raise AccessDenied("外发授权或隐私依据已变化，本次没有发送。")
            self.assistant.guard()
        for piece in self.cloud.stream(messages, usage, state, abort):
            _check(abort)
            if not raw:
                clock.mark("first_token")
                if prefix:
                    yield {"type": "delta", "text": prefix}
            raw.append(piece)
            if out := back.feed(piece):
                answer.append(out)
                if not prefix:
                    yield {"type": "delta", "text": out}
        _check(abort)                            # 点了停止，连接被断开时流就是这样结束的
        if out := back.flush():
            answer.append(out)
            if not prefix:
                yield {"type": "delta", "text": out}
        clock.mark("cloud")
        if prefix:
            answer[:] = [self._supplement(rec, "".join(answer), abort)]
        if asked := asking(rec, "".join(answer)):
            answer.append(asked)
            if not prefix:
                yield {"type": "delta", "text": asked}
        rec["usage"]["cloud"] = usage or None
        rec.update(status="done", answered_by="cloud", answer_raw="".join(raw), answer=prefix + "".join(answer),
                   unknown_codes=back.unknown, codes_in_links=back.in_links)

    def ask(self, conversation: str, turn: int, question: str, *, abort: Abort | None = None,
            app=None, run=None,
            gone: Callable | None = None, tz: str | None = None, at: datetime | None = None,
            message: inputs.Message | None = None) -> Iterator[dict]:
        """tz、at：这条消息带来的时区、他说这句话的时刻（见 now）。gone(conn)：入口给的，这个对话或这一轮你发的那句是不是已经彻底删了（见 _write）。删了：抛 Erased，什么都不再写。
        这一轮新加的那条里有他本人的私事、他定了不发或者还没定（rec["sensitive"]，sensitive.py）：不发云端，本地模型照真名、
        原始的资料答（阶段 local）；要发的消息留在 held 里，他点了“发”再发（resend）。没配云端：每一轮都这样在本机答，
        没有要发的消息，也没有 held（rec["no_cloud"]）；挑资料时照抄了原文的这一轮也是（rec["refused"]：原因），他说了别往外发的、
        在那个对话里后来说的、要发的里面说到他说过别往外说的事的（别往外说的一查，kept.py）也是（rec["stay"]）。他这句话里说到发不发云端：先把开着的授权都停了（rec["paused"]），再往下走。
        一开头先读回记住的事那两个文件、读一遍检查清单（_unread）：没读成的记进 rec["unread"]，这一轮打开着的授权都不算数（consent.sendable）。"""
        t_event, clock = self.now(tz, at), _Clock()
        unread = self._unread()
        with self.pool.connection() as conn:
            since = erase.ledger_top(conn)           # 这以后删掉了这一轮要用的资料：不写（_write）
        ext_id = f"{conversation}/{turn}"
        rec = {**blank_turn(conversation, turn, question, self.device_id, self.assistant, self.cloud), "took_ms": clock.took, "unread": unread}
        raw: list[str] = []            # 云端的原始回答，一块一块
        answer: list[str] = []         # 换回真名后的
        state = {"called": False}      # 云端的请求发没发出去（cloud.py 填）
        last = kept.Look(self.pool, self.assistant, here=(conversation, turn), abort=abort)
        try:
            if message:
                message.stamp(rec)
            self._heed(message.user if message else inputs.read(question).user, rec, clock,
                       partial(self._restrict, rec, said_ms=ledger.ms(t_event), gone=gone), abort)
            self._catch_up(conversation, turn, abort)
            with unsent():
                # The turn keeps the signed text. Data is not an instruction to revoke consent.
                prompt = message.prompt() if message else question
                local, opening, words = yield from self._prepare(conversation, turn, prompt, rec, clock, t_event, since, last, abort, app, run, message)
                due = rec.pop("reminders")
                off = "outgoing" in rec and rec["sensitive"]["action"] == "cloud" and self._send_off((conversation, turn), ext_id, t_event, rec, words, gone, since, last)
            prefix = _items(rec) + "\n\n" if rec.get("receipt_first") else ""
            if off:
                clock.mark("write")
                _check(abort)
                yield {"type": "stage", "stage": "cloud", "t_ms": _ms()}
                yield from self._stream(rec, raw, answer, state, clock, abort, last)
            else:
                if "outgoing" in rec:
                    rec["held"] = rec.pop("outgoing")
                yield {"type": "stage", "stage": "local", "t_ms": _ms()}
                if prefix:
                    yield {"type": "delta", "text": prefix}
                direct = rec.pop("_direct", None)
                if rec.get("receipt"):
                    text = rec["receipt"]
                    yield {"type": "delta", "text": text}
                elif direct:
                    text = direct
                    if not prefix:
                        yield {"type": "delta", "text": text}
                else:
                    text = "" if alone(rec) else (yield from self.here(local, question, t_event, rec, conversation, clock, abort, opening))
                if prefix:
                    text = self._supplement(rec, text, abort)
                if lines := self._listing(rec, due, text, abort):
                    text += lines
                    if not prefix:
                        yield {"type": "delta", "text": lines}
                if asked := asking(rec, text):
                    text += asked
                    if not prefix:
                        yield {"type": "delta", "text": asked}
                seqs = {x["seq"] for x in rec["found"]}
                more = [ref for _, _, ref, _ in due if ref["seq"] not in seqs]                # 提醒清单也算用到了：删除靠 found 找这一轮
                rec.update(found=rec["found"] + more, found_total=rec["found_total"] + len(more))
                rec.update(status="done", answered_by="local", answer=prefix + text)
            clock.total()
            seq = self._write(ext_id, t_event, rec, gone, since)
            if seq is None:
                raise Erased(ext_id)
        except (GeneratorExit, Exception) as e:   # GeneratorExit：调用方不要了（8090 那边连接断了）
            clock.total()
            if isinstance(e, Erased):                # 删了：什么都不再写
                raise
            stopped = isinstance(e, (GeneratorExit, Cancelled)) or bool(abort and abort.fired)   # 断开连接引起的错也算停止
            rec.update(status="failed", error="cancelled" if stopped else error_text(e),
                       error_code="cancelled" if stopped else error_code(e), cloud_called=state["called"])
            rec.pop("_direct", None)
            if isinstance(e, ContextLimit):
                rec["budget_rejection"] = e.evidence
            if raw:                                  # 云端已经答了一半：答到哪儿也留着
                rec.update(answer_raw="".join(raw), answer=None if rec.get("receipt_first") else "".join(answer))
            if self._write(ext_id, t_event, rec, gone, since) is None and not isinstance(e, GeneratorExit):
                raise Erased(ext_id) from e
            if stopped and not isinstance(e, (GeneratorExit, Cancelled)):
                raise Cancelled("cancelled") from e
            raise
        if prefix:
            # Only completed, persisted supplementary text reaches a client.
            yield {"type": "delta", "text": rec["answer"][len(prefix):]}
        yield {"type": "done", "conversation": conversation, "turn": turn, "seq": seq, "answer": rec["answer"],
               "answered_by": rec["answered_by"], "outgoing": rec.get("outgoing"), "sensitive": rec.get("sensitive"), "stay": rec.get("stay"),
               "refused": rec.get("refused"), "caught": rec.get("caught", []), "unknown_codes": rec.get("unknown_codes", []), "took_ms": clock.took}

    def _current(self, conn: Connection, ext_id: str) -> dict:
        """这一轮的当前版本（seq、t_event、payload）。彻底删了：抛 Erased。"""
        row = conn.execute(_turns_sql(True) + " AND r.ext_id = %s", (SOURCE, TURN, DEVICE, ext_id)).fetchone()
        if row is None:
            raise Erased(ext_id)
        return row

    def _masked(self, conversation: str, old: dict, part: str) -> tuple[dict, Dictionary]:
        """换过代号、还没发的那一份（part：留着没发的 held，正要发的 outgoing）照这一刻的词典再过一遍（rechecked）：换的时候还没判成隐私的、
        他后来写进词典的（和平常的词同形的也是）、别的对话里换过代号的名字，备忘里听着像它们的写法，他在这个对话里说过的密码，这时才换得掉。
        返回（这一轮换过以后的样子：那一份、codes、caught、removed、scan；这一刻的词典）。代号接着这个对话全部的轮次编（codebook）：后面几轮可能已经用掉了下一个号。词典读不懂：DictionaryError；换完太长：Refused。"""
        with self.pool.connection() as conn:
            words = dictionary.load(conn, self.dictionary)
            told, others = memory.values(conn), known_codes(conn)
            every = [*turns(conn, conversation), old]
            book, held, alike = codebook(every), old[part], heard(conn, words, old["found"])
        p = Pseudonymizer(book, words, old["turn"], named(old["entities"]), old["seen"], alike, told)
        messages, history = fitted(rechecked(p, held["messages"], others, heard_here(every), [x["found"] for x in old["scan"]["words"]]), held["history"])
        first = len(held["messages"]) - 1 - 2 * len(held["history"])
        lines = [*held["note_lines"][:first], *held["note_lines"][len(held["note_lines"]) - 1 - 2 * len(history):]]
        mine = codes_in(m["content"] for m in messages if m["role"] != "system") | {c["code"] for c in old["codes"]}
        return {**old, part: {**held, "messages": messages, "history": history, "note_lines": lines}, "caught": [*old["caught"], *p.caught],
                "scan": {**old["scan"], "replaced": [*old["scan"]["replaced"], *p.scanned]}, "removed": [*old["removed"], *p.removed], "codes": [c for c in book.codes if c["code"] in mine]}, words

    def _unread(self) -> list[str]:
        """往外发以前，他写在文件里的话先读回来：记住的事那两个文件、检查清单。返回没读成的。"""
        return memory.unread(self.files) + checklist.unread(self.files, self.checklist)

    def resend(self, conversation: str, turn: int, why: dict, gone: Callable | None = None) -> None:
        """这一轮先只在本机答了（held），他点了发：发给云端重答。why：他点的那一下（secretary/consent.py 的 answer：by、learn_id，
        topics 问的哪几类，seq 那一下在总账里的编号），记进 resent。
        先读回记住的事那两个文件、读一遍检查清单（_unread），照这一刻的词典再查一遍（_masked），再查里面说没说到他说过别往外说的事（kept.Look），都不拿着锁；再在一个事务里（拿着收件的锁）核一遍。
        这一轮、词典在这之间变了：从头来。
          held 的出处（consent.origin）里，写下以后有一样彻底删了：不发，写一版 resent.state gone。held 里抄着它，删掉的不能再发出去；以后再点也不发
          出处里有一处这会儿不能发（他后来说了别往外发、还没认过）；那几个文件有没读成的，点了以后写进去的有一条还没看过；
          认出的、出处带着的有一类，不是他这次点的（点了以后那一类的授权又动过也不算），此刻也没开着：
          里面说到他说过别往外说的事，或者查完以后他又说了一句别往外说的（这个对话里点以前说的不算）：
          不发，写一版 resent.state withdrawn、为什么、是哪几类没开着（back：卡片再问的时候把它们也写上）
          都是：历史照这一刻的授权再筛一遍，真正要发的写进 outgoing，写一版 sending，写完紧接着就发
        答完写一版 done（answered_by cloud，本机的回答留在 local_answer）。出错（词典读不懂的、连不上本机模型没法查的也是，什么都没发）：写一版 failed（本机的回答照旧，
        held 留着，换过的代号也留着；请求到了云端的，cloud_called、outgoing 也留着：发出去过就要留底），再抛出去。答的时候用到的删了：云端答的不要，写一版 gone（_dropped）。
        每一版 status 都是 done，App 不当它在跑。
        不是本机答的（已经有云端的回答）：什么都不做。"""
        if self.cloud is None:
            raise NotConfigured("没配云端模型的 key：在 .env 里填 LOCAL_HELPER_CLOUD_KEY（见 docs/秘书网关.md）")
        ext_id, clock, resent = f"{conversation}/{turn}", _Clock(), {**why, "t_ms": _ms()}

        def failed(e: Exception, called: bool, now: dict) -> None:
            fail = {**old, **now, "resent": {**resent, "state": "failed", "error": error_text(e),
                                             "error_code": "dictionary" if isinstance(e, DictionaryError) else error_code(e)}}
            if self._write(ext_id, row["t_event"], fail, gone, since) is None:
                self._dropped(ext_id, resent, called, gone)
        rec = None
        while rec is None:
            unread = self._unread()
            with self.pool.connection() as conn:
                since = erase.ledger_top(conn)
                row = self._current(conn, ext_id)
            old = row["payload"]
            prior = old.get("resent") or {}
            if old["answered_by"] != "local" or prior.get("state") == "gone" or prior.get("seq", 0) >= why["seq"]:
                return
            try:
                fresh, words = self._masked(conversation, old, "held")
                last = kept.Look(self.pool, self.assistant, clicked=(conversation, why["seq"]))
                last.at(fresh["held"]["messages"], fresh["codes"])
                attempt = self._resending(conversation, ext_id, row, fresh, words, unread, why, resent, gone, since, last)
                if attempt is not None:
                    rec, checkpoint = attempt
            except (DictionaryError, Refused, ModelUnavailable) as e:
                failed(e, False, {})
                raise
        if rec["resent"]["state"] != "sending":
            return

        def recheck():
            # A sending checkpoint is not authority. Use the identical rule at the final call boundary.
            current = self._resending(conversation, ext_id, row, fresh, words, self._unread(), why, resent,
                                      gone, since, last, prepared=(rec, checkpoint))
            return current is not None and current[0]["resent"]["state"] == "sending"

        raw: list[str] = []
        state = {"called": False}
        try:
            for _ in self._stream(rec, raw, [], state, clock, None, last, recheck=recheck):
                pass
            if rec["answered_by"] != "cloud":
                return
        except Erased:
            raise
        except Exception as e:
            clock.total()
            failed(e, state["called"], {k: rec[k] for k in ("held", "codes", "caught", "removed", *(("outgoing", "cloud_called") if state["called"] else ()))})
            raise
        clock.total()
        del rec["held"]
        rec.update(local_answer=old["answer"], displayed=[], listed=[], resent={**rec["resent"], "state": "done", "took_ms": clock.took})
        if self._write(ext_id, row["t_event"], rec, gone, since) is None:
            self._dropped(ext_id, resent, True, gone)

    def _resending(self, conversation: str, ext_id: str, row: dict, fresh: dict, words: Dictionary, unread: list[str],
                   why: dict, resent: dict, gone: Callable | None, since: int, last: kept.Look, *,
                   prepared: tuple[dict, int] | None = None) -> tuple[dict, int] | None:
        """Prepare a single attempt, or revalidate exactly that attempt at dispatch.

        Only preparation may refresh a changed turn. No transaction spans a network call.
        On withdrawal restore the local answer. Never copy erased data back from an old snapshot.
        """
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            current = self._current(conn, ext_id)
            old = row["payload"]
            same_words = dictionary.load(conn, self.dictionary) == words
            if not prepared and (current["seq"] != row["seq"] or not same_words):
                return None
            if prepared and current["payload"].get("resent") != prepared[0]["resent"]:
                return None  # A later recovery or attempt owns the head.
            changed = prepared and (prepared[1] != current["seq"] or not same_words)
            sources = consent.origin(conn, turns(conn, conversation), current["payload"])
            lost = consent.gone(conn, sources) or self._lost(conn, ext_id, current["payload"], since)
            if lost or changed or not consent.current_click(conn, conversation, old["turn"], why):
                # Preserve concurrent edits and redactions. Never leave the tentative
                # sending checkpoint as evidence that we made a new call.
                reason = (dict(state="gone", why=GONE) if lost else
                          dict(state="withdrawn", why="授权设备、卡片或待发资料已变更"))
                rec = {**(current["payload"] if lost or changed else old), "resent": {**resent, **reason}}
                if not old.get("cloud_called"):
                    rec.pop("outgoing", None)
                    rec["cloud_called"] = False
            else:
                grants = consent.sendable(conn, unread)
                past = consent.carried(conn, {0: sources}, clicked=(conversation, why["seq"]))[0]
                topics = list(dict.fromkeys([*old["sensitive"]["found"], *(past or [])]))
                if prepared:
                    topics = list(dict.fromkeys([*topics, *prepared[0]["outgoing"]["topics"]]))
                denied = self._resend_denial(conn, why, grants, topics, past, unread, last)
                if not denied and not self._may_send(conn, behind(turns(conn, conversation), current["payload"], "shown")):
                    denied = {"state": "withdrawn", "back": [], "why": sensitive.STAY["disclosure"]}
                if denied:
                    rec = {**old, "kept": last.note(), "resent": {**resent, **denied}}
                elif prepared:
                    outgoing = prepared[0]["outgoing"]
                    if cleared(conn, conversation, outgoing, topics, grants)["messages"] == outgoing["messages"]:
                        return prepared
                    rec = {**old, "resent": {**resent, "state": "withdrawn", "why": "待发历史的授权已变更"}}
                else:
                    out = cleared(conn, conversation, fresh["held"], topics, grants)
                    rec = {**fresh, "kept": last.note(), "cloud_called": True, "outgoing": {**out, "model": self.cloud.model},
                           "resent": {**resent, "state": "sending"}, "models": {**old["models"], "cloud": self.cloud.model},
                           "usage": {**old["usage"]}}
                    self._apart(conn, ext_id, rec, since)
            seq = self._append(conn, ext_id, row["t_event"], rec, gone, None)
            if seq is None:
                raise Erased(ext_id)
            return rec, seq

    @staticmethod
    def _resend_denial(conn, why, grants, topics, past, unread, last):
        clicked = {k for k in why["topics"] if grants[k]["seq"] < why["seq"]}
        back = [k for k in topics if k not in clicked and grants[k]["send"] is not True]
        wait = consent.waiting(conn, unread, why["seq"]) or next((grants[k]["wait"] for k in back if grants[k]["wait"]), None)
        said = last.later(conn) or last.hit
        if not (back or wait or past is None or said):
            return None
        closed = [k for k in back if not grants[k]["wait"]]
        asked, more = [k for k in closed if k in why["topics"]], [k for k in closed if k not in why["topics"]]
        reasons = [*([f"点了以后{sensitive.names(asked)}又改成了不发或者先问"] if asked else []),
                   *([f"里面还有你的{sensitive.names(more)}，这会儿没开着"] if more else []),
                   *([HELD] if past is None else []), *([sensitive.STAY["kept"]] if said else []), *([wait] if wait else [])]
        return {"state": "withdrawn", "back": closed, "why": "；".join(reasons)}

    def _dropped(self, ext_id: str, resent: dict, sent: bool, gone: Callable | None) -> None:
        """重答的时候，这一轮用到的有一样彻底删了：手里的（云端的回答、照删以前读的那一版改的）都不写，照总账里现在的那一版写 gone。
        resent：他点的那一下；sent：发出去了没有。这一轮自己删了：抛 Erased。"""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            row = self._current(conn, ext_id)
            if self._append(conn, ext_id, row["t_event"], {
                    **row["payload"], "resent": {**resent, "state": "gone", "why": GONE_LATE if sent else GONE}}, gone, None) is None:
                raise Erased(ext_id)
