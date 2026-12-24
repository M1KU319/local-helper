"""词典（docs/词典.md）和总账里判过的名字（secretary/names.py 的决定记录）合起来用。

· 判成隐私、拿不准的名字是底线：文件里没有它也照样换代号（load）。放行只有两种：他自己写进「不换」，在卡片上点过“不是”（那是更新的一条决定）。
· 「不换」里程序自己判成公开写进去的（kept）放行得弱：本地模型把它列成人物时照换。
· 文件末尾带版次（handfile.py）：总账里哪一条名字的决定以前的都写进去了（那条记录的 seq）。先记总账、再写文件（tend），断在中间、他拿旧的
  一份存了盘，版次就比总账的旧：后来的几条再写一遍。文件里还在「不换」的，是程序以前写的、后来改判了的，不算他放行的。
· 没有版次的（没存完整）、空的、不在的、读不懂的：load 报错，什么都不发。tend 照上次完整的那一份（表 dictionary_copy）和总账补好它；
  读不懂的不去盖它，等他改。
"""

from __future__ import annotations

from pathlib import Path

from psycopg import Connection

from . import handfile
from .pseudonym import KEEP, OTHER, PENDING, TEMPLATE, Dictionary, DictionaryError, DictionaryText, dictionary_rows, key, mark_short, read_dictionary
from .secretary import DECISION, SERVER, SOURCE, decisions

PRIVATE, PUBLIC, UNSURE = decisions.VERDICTS
WORD = "普通词"
# 类别 → 判成隐私时写进词典的哪一节
SECTION = {"人物": "人物", "公司": "公司", "机构": "机构", "项目": "项目", "地点": "地点", "地址": "地址", "账号": "账号", "设备": "设备",
           "名人": "人物", "品牌": "公司", "软件": "项目", "作品": OTHER, WORD: OTHER, OTHER: OTHER}


def judged(conn: Connection) -> dict[str, dict]:
    """判过的名字：key(名字) → 最近一条决定记录的 payload，加上 seq 和 was_public（这以前程序自己判成过公开、写进过「不换」）。"""
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT seq, payload FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
                          " AND payload->>'point' = %s ORDER BY seq", (SOURCE, DECISION, SERVER, decisions.NAME)):
        k = key(r["payload"]["detail"]["name"])
        old = out.get(k)
        out[k] = {**r["payload"], "seq": r["seq"], "was_public": bool(old) and (
            old["was_public"] or old["detail"]["verdict"] == PUBLIC) and old["basis"] != decisions.SAID}
    return out


def _version(conn: Connection, text: str) -> int | None:
    """文件写着的版次；没有、写着几个、比总账还新（换过库）：None。"""
    marks = handfile.versions(text)
    top = conn.execute("SELECT coalesce(max(seq), 0) AS n FROM records").fetchone()["n"]
    return max(marks) if len(marks) == 1 and max(marks) <= top else None


def _copy(conn: Connection) -> str | None:
    r = conn.execute("SELECT text FROM dictionary_copy").fetchone()
    return r and r["text"]


def _his(d: dict, at: int | None) -> bool:
    """「不换」里有这个判成隐私、拿不准的名字：算他放行的吗。这一条决定还没写进这份文件的时候有两种不算：程序以前判成过公开（是程序写的，还没来得及
    挪走）；这一条就是他刚答的（“是我的隐私”比文件里的新）。"""
    return at is not None and d["seq"] <= at or not d["was_public"] and (at is None or d["basis"] != decisions.SAID)


def load(conn: Connection, path: Path) -> Dictionary:
    """要换代号发出去时用的词典：文件里的，加上总账里判过、文件里没有的。文件不在、没存完整、读不懂：DictionaryError，什么都不发。"""
    try:
        _, text = read_dictionary(path)
    except FileNotFoundError:
        raise DictionaryError(f"词典 {path} 不在了，先不发：秘书一分钟内会补好，再发一次") from None
    known = judged(conn)
    at = _version(conn, text)
    if at is None and (known or _copy(conn) is not None):
        raise DictionaryError(f"词典 {path} 没有存完整（末尾少了“第 N 版”那一行），先不发：秘书一分钟内会补好，再发一次")
    if not text.strip():
        raise DictionaryError(f"词典 {path} 是空的，先不发：秘书一分钟内会补好，再发一次")
    d = Dictionary.parse(text, path)
    kept, there = set(map(key, d.keep)), {key(v) for v in [*(v for _, vs in d.entries for v in vs), *d.pending]}
    shut = set()                                         # 在「不换」里、又不算他放行的
    for k, x in known.items():
        verdict, name = x["detail"]["verdict"], x["detail"]["name"]
        if verdict == PUBLIC or k in there or k in kept and _his(x, at):
            continue
        shut.add(k)
        if verdict == PRIVATE:
            d.entries.append((SECTION[x["detail"]["kind"]], [name]))
        else:
            d.pending.append(name)
            d.counted.append(name)
    if shut & kept:
        d.keep = [v for v in d.keep if key(v) not in shut]
    d.kept = [v for v in d.keep if (x := known.get(key(v))) and _written(x) == KEEP and x["basis"] != decisions.SAID]
    return d


def tend(conn: Connection, path: Path) -> str | None:
    """把词典文件弄成该有的样子：没写进去的决定写进去，没存完整的补好，一个字的别名标上。读不懂：DictionaryError，不动它。
    补了东西：返回要告诉他的一句。只有秘书的入口调（names.py，拿着 _FILE）。"""
    while True:
        known, copy = judged(conn), _copy(conn)
        try:
            raw, text = read_dictionary(path)
        except FileNotFoundError:
            raw, text = None, ""
        text, at, said = _whole(text, known, copy, path, lambda text: _version(conn, text))
        book = DictionaryText(handfile.bare(text).rstrip() + "\n")
        for d in sorted(known.values(), key=lambda d: d["seq"]):
            if at is None or d["seq"] > at:
                _settle(book, d, at)
        body = mark_short(book.text())
        Dictionary.parse(body, path)                     # 自己写的也要读得出，读不出不换
        text = f"{body}\n{handfile.mark(max([at or 0, *(d['seq'] for d in known.values())]))}\n"
        if text != raw and not handfile.swap(path, raw, text):
            continue                                     # 他刚好存了盘：从头再来
        if text != copy:
            with conn.transaction():
                conn.execute("INSERT INTO dictionary_copy (text) VALUES (%s) ON CONFLICT (one) DO UPDATE SET text = excluded.text", (text,))
        return said


def _written(d: dict) -> str | None:
    """一条决定写在哪一节：隐私写进对应的节，公开写进「不换」，拿不准写进「待确认」。公开的普通词不写（以后有个人也叫这个名字，写了就换不掉了），
    他答的照写。"""
    x = d["detail"]
    if x["verdict"] == PUBLIC:
        return None if x["kind"] == WORD and d["basis"] != decisions.SAID else KEEP
    return SECTION[x["kind"]] if x["verdict"] == PRIVATE else PENDING


def _settle(book: DictionaryText, d: dict, at: int | None) -> None:
    """一条决定写进词典（_written）。别的节里已经有的是他写的、挪过的，不动。没有版次的文件里没有公开的那几个：可能是他拿走的，不补。"""
    x = d["detail"]
    if at is None and x["verdict"] == PUBLIC and d["basis"] != decisions.SAID:
        return
    book.place(x["name"], _written(d), movable=(PENDING,) if x["verdict"] == PUBLIC or _his(d, at) else (PENDING, KEEP),
               count=x.get("count", 0) if x["verdict"] == UNSURE else None)


def _whole(text: str, known: dict[str, dict], copy: str | None, path: Path, version) -> tuple[str, int | None, str | None]:
    """（补全了的全文，它的版次，要告诉他的一句）。text：读到的，不在是空的；version(全文)：写着的版次，None 是可能没存完整。
    不是半截、又有认不出的行：DictionaryError。"""
    at = version(text)
    if at is None and copy is not None and (not text.strip() or copy.startswith(text.rstrip("\n"))):
        return copy, version(copy), "词典没了、空了或者只剩半截，我照上次完整的那一份补回来了"
    if not text.strip():                                 # 从头建：判过的全写进去
        return TEMPLATE, 0, "词典没了（或是空的），我照判过的名字重建了一份。你自己手写的那几行我这里没有，补不回来：想起来再加上" if known else None
    Dictionary.parse(text, path)
    if copy is None or at is not None:
        return text, at, None
    # 可能没存完整：他写的都留着，上次有、这次没有的行补回去（「不换」里的不补：可能是他拿走的）
    book, n = DictionaryText(text), 0
    for _, section, row, values in dictionary_rows(copy):
        if section != KEEP and any(v not in book for v in values):
            book.add(section, row)
            n += 1
    return book.text(), None, f"词典末尾少了“第 N 版”那一行，可能没存完整：上次有、这次没有的 {n} 行我补回去了，真不要的再删一次" if n else None
