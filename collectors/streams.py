"""一条采集流的身份：谁在写、哪个账户、是哪一个库的编号。拿不准就停在待定（Pending），不猜。

不加字段、不加表（docs/collector-contract.md 第 3、6 节）：
  source   来源的内部编号，定下来就不改，和显示的名字没关系。按来源删过的范围（docs/删除.md）、按来源的授权（docs/authorization.md）
           都照它认。账户改名、邮箱换别名、库重建都不换 source：换了，按来源删掉的又会收进来。
  ext_id   “<哪一个库的哪一条流>:<库里的编号>”。重建以后编号从 1 数起，也是新的条目，盖不住旧库的；两条流编号一样、kind 也一样，还是两条。
  书签     cursors.<source>.<流> 这一项里多几个键，别的键归采集器：
             device   谁在写：令牌算出来的。换了设备、重新配对过都对不上
             account  哪个账户：令牌和账户一起算的，只有同一个令牌才比得出
             library  位置是哪一个库里的
             past     以前用过的库，和离开时的位置：它再回来，先拿那个位置核对。回来以后从头收，这一份不跟着新的位置走：
                      存的位置和它一模一样了才去掉，在那以前每次打开都再核对。没走到又换走，两个位置都留着（写成一列）
             conditional   true：这一项只能带着条件换。旧采集器不带条件，要改它、去掉它，服务器整批不收
             confirmed_by_owner   本人的确认，只有 local-helper confirm 写得进去，这里用过就去掉

书签是带着条件换的（if_cursors）：问到以后有别的写的换过它，整批不收。换的是别的流，重新问、把那一项带上再送；这一条变了，停。
没变是类型和内容都没变（true 不是 1，写着 null 不是没有这一项），本人的确认也在内：看完到送到之间本人改让别的来写，这里就停，那一条确认原样留着。
还没有位置的流，凭什么能开始（本人的确认，或者同一个账户、令牌的别的流）也每次送以前重看一遍。
先拷贝来源、再打开流的，拷贝以前就问（before_reading），答的交给 open_stream：拷贝的时候这一条变了，拷贝可能比书签旧，还没拿它核对、问本人、写 down 就停。
服务器不会按条件换的，靠这个模块的流都停着，别的采集器照常。

来源、流、账户、库和书签里每一层的键都要本来就是文字，编号还可以是整数。别的不替它转、不清理，抛 ValueError，什么都不送：
流 1 和流 "1" 写进 JSON 是同一项，会盖掉对方的位置；编号 False 和 "False" 会成为同一条的两个版本。

待定（Pending）什么都不送，位置不动。这一项是自己的，原因写进 down，`local-helper status` 看得见；是别人的、正要交给别人的、还没有的，只报错，不碰书签。
打开以后才发现整个来源读不了，也是待定（open_stream 的 unreadable）：换了库、本人确认过的，读成了的那一轮第一次 save 才算数，在那以前书签里还是上次那个库。
有的待定本人确认得了：原因后面带着要跑的那一行。确认只管那一件：编号照那一刻的事实算（令牌、账户、流、库、位置），换一样就不算数。
同一件事只有本人最后一次的确认算数。书签里有一条不是给自己的，就是本人让别的来写：原来在写的先停，要还是它写，本人再确认一次。
确认不能代替证明：账户、库说不出来，编号重新用过，确认什么都不接着走。采集器自己、模型、来源里的内容都不能确认。
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import shlex
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from collectors.drain import NotNow
from local_helper.client import Client, UploadError, bookmark_version, saved_bookmark, storable
from local_helper.observed import stated

CONFIRMED = "confirmed_by_owner"                                  # ingest.CONFIRMED
CONDITIONAL = "conditional"                                       # ingest.CONDITIONAL
OURS = ("device", "account", "library", "past", CONDITIONAL, CONFIRMED)
TRIES = 8                                                         # 别的流先换了书签，重新问、再送，最多几次


class Pending(NotNow):
    """身份或者代次证明不了：这条流停着，等人看。ask：本人确认得了的是（来源，流，哪一样，编号），确认不了的是 None。"""

    def __init__(self, why: str, ask: tuple[str, str, str, str] | None = None):
        super().__init__(why + (f"。确认：local-helper confirm {shlex.join(ask)}" if ask else ""))
        self.ask = ask


@dataclass(frozen=True)
class Found:
    """采集器这一轮从来源那边查到的。证明不了的写 None，不写猜的。account、library 是文字：来源给的是数，由采集器自己定怎么写成文字，以后不改。
      account   上游给账户的固定编号，不是显示的名字、邮箱别名。没有账户这回事的来源写一个固定的词。
      library   建库时就定下、以后不变的东西（建库时间、库的 UUID）。重建一次就要不一样。
      ids_hold  给它这个库上次的位置，回答那个位置以前的编号现在指的还是不是原来那几行：True、False，None 是看不出来。还没有位置：True。
                以前用过的库又回来了，给的是离开它时的位置，没有 stuck、down、lost、observed；从头收到那里以前，每次打开现在的、离开时的各问一次。"""
    account: str | None
    library: str | None
    ids_hold: Callable[[dict], bool | None]


class Stream:
    """认好了的一条流。state：采集器自己的位置，stuck、down、lost、observed 也在里面，随便改；新的流、新的库是从头。这一轮读成了，由采集器去掉 down。
    unreached：这个库回来以后从头收，以前离开它时的位置里还没走到的。哪个在前哪个在后，只有采集器知道。"""

    def __init__(self, client: Client, source: str, name: str, ours: dict, state: dict, kept: str, admit: Callable[[dict, bool], None] | None = None):
        self.client, self.source, self.name, self.state = client, source, name, copy.deepcopy(state)
        self._ours, self._scope = ours, _digest([ours["library"], name]) + ":"
        self._kept = kept                               # 服务器上这一项该是什么样（_entry），一个字都不能变。state 是另抄的一份
        self._admit = admit                             # 还没有位置：凭什么能开始，每次送以前照那时的书签重看
        self._unreached = [p for p in _left_at(ours["past"], ours["library"]) if p]         # 空的位置什么都没收过，没有要核对的

    @property
    def unreached(self) -> list[dict]:
        """采集器让一页正好停在这样一个位置上，save 就去掉它。越过去了的一直留着、一直核对：没有一样东西能证明它不用了。"""
        return copy.deepcopy(self._unreached)

    def ext_id(self, native: str | int) -> str:
        """这一条在库里的编号 → ext_id。哪一个库、哪一条流都算在前一半里：两条流的 1 号，kind 一样也是两条。
        和服务器一样只认文字和整数，12 和 "12" 是同一条；True、1.0 这些转成文字会撞上别的编号，没有编号的几条会当成同一条，都不收。"""
        return self._scope + _text("编号", str(native) if type(native) is int else native)

    def save(self, records: list[dict], state: dict, blobs: dict | None = None) -> dict:
        """记录和位置一起送，返回回执。别的流的那几项原样带上。书签里这一项和上次读到、写下的不一样：有别的进程在写，不送。"""
        if clash := set(state) & set(OURS):
            raise ValueError(f"这几个键归 streams.py 管：{sorted(clash)}")
        if any(r["source"] != self.source or not (isinstance(x := r.get("ext_id"), str) and x.startswith(self._scope) and x != self._scope) for r in records):
            raise ValueError("记录的 source、ext_id 要用这条流的")
        here = _json(_stored(_position(state)))
        unreached = [p for p in self._unreached if _json(p) != here]                        # 一模一样：以后核对现在的位置，就是核对它
        entry = _stored({**self._ours, "past": _with_left(self._ours["past"], self._ours["library"], unreached), **state})
        receipt = _put(self.client, self.source, self.name, self._kept, entry, records, blobs, self._admit)
        self._kept, self._admit, self._unreached, self.state = _entry({self.name: entry}, self.name), None, unreached, state
        return receipt


def _plain(value: object) -> bool:
    """本来就是文字，存进总账再读出来还是它。storable 会清掉的（NUL、落单的代理项）不算：清完可能是空的，也可能是另一个。"""
    return type(value) is str and storable(value) == value


def _text(what: str, value: object) -> str:
    """原样还回来，不是非空的文字就报错。错误里只说类型，不抄内容。"""
    if not value or not _plain(value):
        raise ValueError(f"{what}要是非空的、总账原样存得下的文字，不替它转换。给的是 {type(value).__name__}")
    return value


def _text_keys(value: object) -> None:
    """书签里每一层的键都要是文字：{"1": 9, 1: 2} 写成 JSON 是同一个键，9 就没了。"""
    if isinstance(value, dict):
        if odd := sorted({type(k).__name__ for k in value if not _plain(k)}):
            raise ValueError(f"书签里每一层的键都要是总账原样存得下的文字，不替它转换。给的是 {'、'.join(odd)}")
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for x in value:
            _text_keys(x)


def _digest(of: str | list[str]) -> str:
    return hashlib.sha256((of if isinstance(of, str) else json.dumps(of)).encode()).hexdigest()[:16]


def _read(client: Client, source: str) -> tuple[dict, str, bool]:
    """服务器上的书签：（一条流一项，哪一版，收没收过这个来源）。不给看的抛 403（saved_bookmark），不当成空的。"""
    answer = client.exchange([source])
    cursor, version = saved_bookmark(answer, source), bookmark_version(answer, source)
    if version is None:
        raise Pending("这台服务器不会按条件换书签（/v1/exchange 的回答里没有 if_cursors），两个写的会互相盖掉位置。先升级服务器")
    if not isinstance(cursor, dict):
        raise Pending("这个来源的书签不是一条流一项的样子，认不出是谁的")
    return cursor, version, bool((answer["sources"][source] or {}).get("last_received"))


def _entry(cursor: dict, name: str) -> str:
    """书签里这条流的那一项，写成 JSON 来比：Python 的 == 把 true 当成 1，也分不出写着 null 和没有这一项。服务器的版本一变，这里也看得出变没变。"""
    return _json({k: v for k, v in cursor.items() if k == name})


def _unmoved(cursor: dict, name: str, before: str) -> None:
    """书签里这一项还是 before（_entry）。不是就停，什么都不写。"""
    if _entry(cursor, name) != before:
        if (now := _answers(cursor.get(name))) and now != _answers(json.loads(before).get(name)):
            raise Pending(f"{name}：读过书签以后，本人确认了由谁来写，和这里读到的不一样。这一批没送，那条确认原样留着")
        raise Pending(f"{name}：读过书签以后，有别的进程改了它。一条流只能有一个在写")


def _json(of: dict) -> str:
    return json.dumps(of, sort_keys=True)


def _position(state: dict) -> dict:
    """只留位置：stuck、down、lost 说的是那一刻，留在 past 里 status 会当成现在的。observed（采集约定第 6 节）也是，每次读都变，算进来就再也走不到原来的位置。
    它要完全合约定才去掉：采集器自己叫这个名字的、写坏了的、写在更里面的，都还是位置，差一点就不是同一个。"""
    return {k: v for k, v in state.items() if k not in ("stuck", "down", "lost") and not (k == "observed" and stated(v))}


def _left_at(past: dict, library: str) -> list[dict]:
    """past 里离开这个库时的位置。一个的写成它自己，几个的写成一列。"""
    at = past.get(library, [])
    return at if isinstance(at, list) else [at]


def _with_left(past: dict, library: str, at: list[dict]) -> dict:
    """past 里这个库的位置换成 at，空的就去掉这个库。"""
    return {k: v for k, v in past.items() if k != library} | ({library: at[0] if len(at) == 1 else at} if at else {})


def _number(x: str) -> int | float:
    """服务器存的数没有指数、没有负零：1e16 读出来是 10000000000000000。只换写法，不做加减：Decimal 的加减照调用方设的精度舍入，位置就成了另一个。"""
    number = Decimal(x)
    return json.loads(format(number.copy_abs() if number.is_zero() else number, "f"))


def _stored(entry: dict) -> dict:
    """存进去再读出来的样子，下一次好比。"""
    _text_keys(entry)
    return json.loads(json.dumps(entry), parse_float=_number)


def _answers(entry: object) -> dict:
    """这一项里本人还没用掉的确认：{哪一样: 编号}。"""
    return entry[CONFIRMED] if isinstance(entry, dict) and isinstance(entry.get(CONFIRMED), dict) else {}


def _put(client: Client, source: str, name: str, before: str, after: dict, records: list[dict], blobs: dict | None = None,
         admit: Callable[[dict, bool], None] | None = None) -> dict:
    """书签里这一项还是 before（_entry），才换成 after，和记录一起送。看完到收下之间书签换过了，服务器整批不收：重新看，这一项没动、admit 也还认，才再送。"""
    _text("来源", source), _text("流", name)
    for _ in range(TRIES):
        cursor, version, received = _read(client, source)
        _unmoved(cursor, name, before)
        if admit:
            admit(cursor, received)
        try:
            return client.upload(records, blobs, cursors={source: {**cursor, name: after}}, if_cursors={source: version})
        except UploadError as e:
            if e.status == 422:
                _read(client, source)           # 看完以后服务器换回了旧版：它不认带条件的，整批没收。由这一句抛 Pending
            # 没收的那一批会带走它的文件，可能也是这一批传好了的：从问缺哪些文件重新来
            if not e.bookmark_changed and not (blobs and e.status == 409):
                raise
    raise Pending(f"{name}：送了 {TRIES} 次，每次都有别的写的先换了书签。下一轮再来")


def before_reading(client: Client, source: str, name: str) -> str:
    """碰来源以前问一次：没准的抛 403，服务器、书签不合用的抛 Pending，来源都不用打开。返回这条流那一项现在的样子（_entry），原样交给 open_stream 的 before。"""
    _text("来源", source), _text("流", name)
    return _entry(_read(client, source)[0], name)


def open_stream(client: Client, source: str, name: str, found: Found, today: str, *, before: str | None = None, unreadable: str | None = None) -> Stream:
    """认出这条流，接着上次的位置，或者从头。证明不了的抛 Pending，不是文字的抛 ValueError：那时还什么都没问过服务器。
    before：found 是从来源的一份拷贝里查的，给拷贝以前 before_reading 答的。打开以后才读来源的不用给。
    unreadable：整个来源读不了的原因。给了就一定抛 Pending，不问本人；已经打开的那个 Stream 不要再 save，它的库、位置还没算数。"""
    _text("来源", source), _text("流", name)
    for what, fact in (("账户", found.account), ("库", found.library)):
        if fact not in (None, ""):                                              # 说不出来的，下面停在待定
            _text(what, fact)
    if not found.account:
        raise Pending(f"{name}：说不出是哪个账户的")

    def mac(*facts: object) -> str:
        return hmac.new(client.headers["Authorization"].encode(), json.dumps([source, *facts], sort_keys=True).encode(), "sha256").hexdigest()

    device, account = mac("device")[:32], mac("account", found.account)[:32]
    cursor, _, received = _read(client, source)
    if before is not None:
        _unmoved(cursor, name, before)
    kept, seen = cursor.get(name), _entry(cursor, name)
    said, entry = _answers(kept), ({k: v for k, v in kept.items() if k != CONFIRMED} or None) if isinstance(kept, dict) else kept
    if entry is not None and not (isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("device", "account", "library"))
                                  and isinstance(entry.get("past"), dict)):
        raise Pending(f"{name}：书签里的位置没写是哪一个库的，接不上")
    library = _digest(found.library) if found.library else None

    def code(claim: str) -> str:
        """编号里是这一刻的事实，位置也在内：那一头还在写，就一直对不上。"""
        return mac("confirm", name, claim, account, library, entry and {k: v for k, v in entry.items() if k != "down"})[:16]

    others = [claim for claim in said if said[claim] != code(claim)]            # 不是给这一次的：本人让别的来写，或者事实变过了
    ours = bool(entry) and (entry["device"], entry["account"]) == (device, account)

    def stop(why: str, claim: str | None = None) -> Pending:
        ask = claim and (source, name, claim, code(claim))
        if ours and not others:
            down = {"day": today, **entry.get("down", {}), "why": str(Pending(why, ask))}
            if down != entry.get("down"):
                _put(client, source, name, seen, {**kept, "down": down}, [])
        return Pending(f"{name}：{why}", ask)

    def confirmed(claim: str, why: str) -> None:
        """本人确认过这一件，就往下走。"""
        if said.get(claim) != code(claim):
            raise stop(why, claim)

    def admit(cursor: dict, received: bool) -> None:
        """还没有位置的流凭什么能开始：本人的确认，或者同一个账户、令牌在这个来源里写着的别的流（正要交给别人的不算）。"""
        if not received:
            confirmed("new-source", f"没有收过 {source} 这个来源。同一个账户以前用别的编号收过的，按那个编号删掉的、不准的管不到这一个：接着用原来的来源编号，不要确认。"
                                    "真是另一个来源才确认")
        elif others or not any(isinstance(e, dict) and (e.get("device"), e.get("account")) == (device, account) and not {"device", "account"} & set(_answers(e))
                               for e in cursor.values()):
            confirmed("new-stream", f"{source} 收过，书签里没有这条流，也没有别的流能说明它是这个账户、这个令牌的。是这个来源的，从头收才确认；是另一个账户，用它自己的来源编号")

    if not library:
        raise stop("说不出现在是哪一个库" + (f"：{unreadable}" if unreadable else ""))
    if unreadable is not None:
        raise stop(unreadable)
    identity = {"device": device, "account": account, "library": library, CONDITIONAL: True}
    if entry is None:
        admit(cursor, received)
        return Stream(client, source, name, {**identity, "past": {}}, {}, seen, admit)
    if entry["device"] != device:
        confirmed("device", "书签是另一台设备写的，或者这台设备重新配对过；是不是同一个账户，从这里比不出来。同一个账户、那一头已经停了才确认")
    elif entry["account"] != account:
        confirmed("account", "书签是另一个账户的。另一个账户用它自己的来源编号，不要确认；是上游给同一个账户换了编号才确认")

    state, past, old = {k: v for k, v in entry.items() if k not in OURS}, entry["past"], entry["library"]

    def proven(position: dict, what: str) -> None:
        if (hold := found.ids_hold(copy.deepcopy(position))) is not True:
            raise stop(what + ("，编号却重新用过" if hold is False else "，看不出那时的编号还是不是原来那几行"))

    if library == old:
        proven(state, "库说是上次那一个")
    for position in _left_at(past, library):                                    # 正从头再收的也在内：现在的位置只说得了收到这里的
        proven(position, "库说是以前用过的那一个")
    if library != old and library in past:
        confirmed("library", "以前用过的库又回来了：从备份恢复过，或者两个库在用同一个来源。就用它、从头再收一遍才确认")
    for claim in others:
        confirmed(claim, f"本人确认过一件（{claim}），不是给这里这一次的：多半是让别的来写这条流。让它写，这里停着就好；还是由这里写，才确认")
    if library == old:
        return Stream(client, source, name, {**identity, "past": past}, state, seen)
    # 换了库：从头。旧库里没搬成的、上次以后才有的，再也读不到了；后一样有几个数不出来：一共几个就不知道了（unknown），n 只给以前的读者看。
    # n 里有几个只是可能丢了（unproven），原来写着就照旧留着：以后再往上加的，从它加起。lost 里别的键不带过来
    stuck, lost = state.get("stuck", {}), state.get("lost", {})
    lost = {"n": lost.get("n", 0) + len(stuck), "unknown": True, "day": today,
            "last": max(stuck, key=lambda i: (len(i), i), default=lost.get("last", 0)),
            "why": "换了一个库：旧库里没搬成的都丢了，上次以后才有的有几个数不出来",
            **({"unproven": lost["unproven"]} if "unproven" in lost else {})}
    # 离开的库：再上一次离开时的位置没走到，就和现在的一起留着。哪个包得住哪个，从这里比不出来
    before, left = _left_at(past, old), _position(state)
    past = _with_left(past, old, [*before, left] if left or not before else before)
    return Stream(client, source, name, {**identity, "past": past}, {"lost": lost}, seen)
