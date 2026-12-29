"""邮件采集器：把邮箱里的每封邮件原样取回来，送进 local-helper。

  python -m collectors.imap_mail imap        持续从邮箱取新邮件（只读，不改邮箱里的任何状态）
  python -m collectors.imap_mail dir 文件夹   导入一个文件夹里的 .eml 文件（补历史用）

环境变量：
  LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN        服务器地址和一个有 write 权限的令牌
  IMAP_HOST、IMAP_PORT（默认 993）、IMAP_USER、IMAP_PASSWORD
  IMAP_MAILBOXES（默认 INBOX，多个用逗号分隔，中文名照写）、IMAP_POLL_SECONDS（默认 300）
  MAIL_SOURCE                                 必须写。来源编号，例如 mail:you@example.com，定下来就不改：换了邮箱地址、登录名也还写原来的，
                                             按它删掉的、不准的才都还管得到。没写就停，什么都不收：登录名会换，不照它拼一个。
                                             以前没写过的，编号是 mail:<那时的 IMAP_USER>；没有 IMAP_USER、只导入过文件夹的是 mail:import

MAIL_SOURCE 写的是哪个邮箱，这里核对不了，照写的收。给收过的信换一个编号，按原来的编号删掉的、不准的管不到新的，会又收进来；
两个邮箱写同一个编号，就当成同一个：共用书签，编号对得上的信会漏收。一个邮箱一个编号，换过来以前先想清楚。

采集器只做一件事：整封邮件的原始字节作为文件上传，另写一条 kind=email 的记录指向它。
解析、检索、提取都在服务器上做，以后改解析方式不用重新收信。

“取到哪儿了”的书签（每个邮箱文件夹的 UIDVALIDITY 和 last_uid）由服务器保管：last_uid 以前的每一封都有着落，
收进了总账，或者问过、邮箱里已经没有了。还在、却取不出来或者总账不收的，书签停在它前面，后面的照收，
每一轮再试它；是哪一封、为什么，`local-helper status` 里这个来源的 stuck 看得见（做法见 drain.py）。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import imaplib
import logging
import os
import re
import ssl
import sys
import time
from bisect import bisect_right
from datetime import timezone
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Iterator

from collectors.drain import Mark, NotNow, drain, each, said
from local_helper.client import MAX_PAYLOAD_BYTES, Client, payload_bytes, saved_bookmark, storable, temporary
from local_helper.textview import MAIL

log = logging.getLogger("collectors.imap_mail")
CHUNK = 20
TIMEOUT = 120       # 秒。邮箱那头这么久一个字节都不来，就当断了
LONG = 16_000       # payload 太大时，每个头最多留多少字
_UID_RE = re.compile(rb"\bUID (\d+)")
_DATE_RE = re.compile(rb'INTERNALDATE "[^"]+"')
# 登录被拒、但说了是暂时的（RFC 5530），或者连得太多。别的都当成账号、密码不对
_BUSY_RE = re.compile(r"\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\]|too many", re.I)
# 搜索的结果是一整行 UID。imaplib 一行最多收 1 MB，约 12 万封，再多就报错；放到 10 MB
imaplib._MAXLINE = 10_000_000


def _header(headers: Message, name: str) -> str:
    return str(headers.get(name) or "")


def _ms(date: str) -> int | None:
    """邮件头里的一个时间 → 毫秒。没有、读不懂、年份太早太晚（换了时区总账就放不下）是 None。"""
    try:
        dt = parsedate_to_datetime(date)
        return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp() * 1000) if 2 < dt.year < 9998 else None
    except (TypeError, ValueError, OverflowError):
        return None


def email_to_record(raw: bytes, source: str, received_ms: int | None = None,
                    received_from: str = "server") -> tuple[dict, dict]:
    """一封原始邮件 →（一条记录，它引用的文件）。同一封信从不同文件夹取到、再取一遍，内容完全相同。

    ext_id 是原信的指纹。不用 Message-ID：那是写信的人填的，两封不同的信可以一样，后来的就把前一封盖住了。

    时间是它自己的 Date。没有、读不懂：用它自己最上面那个 Received（最后一站收到的时间，跟着信走）；也没有：用
    received_ms（received_from 是 server：邮箱记的收到时间，file：文件的时间）；都没有就是不知道，记成 0。
    不是照 Date 来的，payload 里的 time_from 写明从哪儿来：received、server、file、unknown。

    采集时间和信的时间一样，不写现在，也不写邮箱记的收到时间：总账按它排先后，从哪个文件夹取、再取几遍都是它，才认得出是同一版。"""
    sha = hashlib.sha256(raw).hexdigest()
    headers = BytesHeaderParser(policy=MAIL).parsebytes(raw)
    payload = {k: v for k, h in
               (("subject", "Subject"), ("from", "From"), ("to", "To"), ("cc", "Cc"), ("date", "Date"),
                ("message_id", "Message-ID")) if (v := _header(headers, h).strip())}
    payload["size"] = len(raw)
    t_ms = _ms(_header(headers, "Date"))
    if t_ms is None:
        t_ms, payload["time_from"] = _ms(_header(headers, "Received").rpartition(";")[2]), "received"
    if t_ms is None:
        t_ms, payload["time_from"] = received_ms, received_from
    if t_ms is None:
        t_ms, payload["time_from"] = 0, "unknown"
    payload = storable(payload)
    if payload_bytes(payload) > MAX_PAYLOAD_BYTES:      # 收件人有几万个。整封信在文件里
        payload = {k: v[:LONG] if isinstance(v, str) else v for k, v in payload.items()} | {"headers_cut": True}
    rec = {
        "source": source, "kind": "email", "ext_id": sha, "t_event_ms": t_ms, "t_captured_ms": t_ms,
        "payload": payload,
        "blobs": [{"sha256": sha, "role": "original", "mime": "message/rfc822"}],
    }
    return rec, {sha: (raw, "message/rfc822")}


def import_dir(client: Client, folder: str, source: str) -> int:
    """导入文件夹里的全部 .eml。可以反复执行，已经有的不会重复。没进去的，别的都导完以后一起说。"""
    if not Path(folder).is_dir():
        raise SystemExit(f"没有这个文件夹：{folder}")
    paths = sorted(p for p in Path(folder).rglob("*") if p.suffix.lower() == ".eml" and p.is_file())
    new, bad = 0, {}

    def put(some: dict[int, Path]) -> dict:
        nonlocal new
        recs, blobs = [], {}
        for p in some.values():
            rec, b = email_to_record(p.read_bytes(), source, int(p.stat().st_mtime * 1000), "file")
            recs.append(rec)
            blobs.update(b)
        new += client.upload(recs, blobs)["new"]
        return dict.fromkeys(some)

    for i in range(0, len(paths), CHUNK):
        got = each(dict(enumerate(paths[i:i + CHUNK])), put, lambda: client.exchange([source]))
        bad |= {paths[i + n]: e for n, e in got.items() if e is not None}
        log.info("已处理 %d/%d 封，新增 %d", min(i + CHUNK, len(paths)), len(paths), new)
    if bad:
        raise SystemExit(f"新增 {new} 封，{len(bad)} 封没进去：\n" + "\n".join(f"{p}：{e}" for p, e in bad.items()))
    return new


def parse_fetch(data: list) -> Iterator[tuple[int, int | None, bytes]]:
    """解析 imaplib 的 FETCH 结果 →（UID，服务器收到时间的毫秒值，原始邮件）。"""
    for i, item in enumerate(data):
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        meta = item[0] + (data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b"")
        m = _UID_RE.search(meta)
        if not m:
            continue
        received_ms = None
        d = _DATE_RE.search(meta)
        if d:
            tt = imaplib.Internaldate2tuple(d.group(0))
            if tt:
                received_ms = int(time.mktime(tt) * 1000)
        yield int(m.group(1)), received_ms, item[1]


def mailbox_name(name: str) -> str:
    """文件夹名写成 IMAP 要的样子（RFC 3501 5.1.3）：带引号；ASCII 照写，& 写成 &-，别的字是夹在 & 和 - 中间的
    base64（UTF-16，/ 写成逗号，不补等号）。「已发送」→ "&XfJT0ZAB-"。"""
    def coded(m: re.Match) -> str:
        return "&" + base64.b64encode(m[0].encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-"

    name = re.sub(r"[^\x20-\x7e]+", coded, name.replace("&", "&-"))
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Imap:
    """一条登录好的邮箱连接，断了能再连一条。connect() → 登录好的 imaplib 连接。"""

    def __init__(self, connect: Callable[[], imaplib.IMAP4]):
        self._connect, self._imap = connect, connect()

    def __getattr__(self, name: str):
        return getattr(self._imap, name)

    def close(self) -> None:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            self._imap.logout()
            return
        with contextlib.suppress(OSError):      # 断了的连接，LOGOUT 发不出去，套接字要自己关
            self._imap.shutdown()

    def reopen(self) -> None:
        self.close()
        self._imap = self._connect()


def sync_mailbox(imap, client: Client, source: str, mailbox: str, boxes: dict) -> int:
    """取一个文件夹里的新邮件，返回新增几封。boxes 是各文件夹的书签，会被原地更新：
    {文件夹: {uidvalidity, last_uid}}，有没收成的再加 ahead、stuck，停住了加 down，丢过的加 lost（见 drain.py 的 Mark）。"""

    def select() -> int:
        typ, data = imap.select(mailbox_name(mailbox), readonly=True)
        if typ != "OK":
            raise NotNow(f"打不开这个文件夹：{data!r}")
        _typ, resp = imap.response("UIDVALIDITY")
        return int(resp[0]) if resp and resp[0] else 0

    def search(uids: str) -> list[int]:
        """这些 UID 里邮箱还有的，从小到大。"""
        typ, found = imap.uid("search", None, f"UID {uids}")
        if typ != "OK":
            raise NotNow(f"问不出有哪些邮件：{found!r}")
        return sorted({int(u) for line in found if line for u in line.split()})

    def take(uids: dict[int, int]) -> dict:
        """取这几封。回答里没有的单独再要一次；还没有，就问它还在不在：不在了就算有着落。"""
        typ, data = imap.uid("fetch", ",".join(map(str, uids)), "(UID INTERNALDATE BODY.PEEK[])")
        mails = {uid: (ms, raw) for uid, ms, raw in parse_fetch(data if typ == "OK" else [])}
        out: dict = {}
        for uid in uids:
            if uid in mails:
                ms, raw = mails[uid]
                rec, blobs = email_to_record(raw, source, ms)
                out[uid] = ([rec], blobs)
            elif len(uids) > 1:
                out |= take({uid: uid})
            elif search(str(uid)):
                why = "回答里没有它" if typ == "OK" else repr(data)      # OK 的回答里可能有信的内容，不往外抄
                out[uid] = NotNow(f"邮件还在邮箱里，取不出来：{why}")
            else:
                out[uid] = ([], {})
        return out

    def hung(e: Exception) -> NotNow:
        """打开这个文件夹、问它有哪些信的时候超时、断线：这一个文件夹的事，别的照取，所以先重连。连不上由它抛出去：是邮箱断了，这一轮到此为止。"""
        imap.reopen()
        return NotNow(said(e))

    def alive() -> None:
        try:
            imap.noop()
        except (imaplib.IMAP4.abort, OSError):      # 有的服务器读到坏了的那封信会把连接断掉：再连一条，接着取别的
            imap.reopen()
            try:
                now = select()
            except (imaplib.IMAP4.abort, OSError) as e:
                raise hung(e) from e
            if now != validity:
                raise NotNow("文件夹刚被重建") from None

    def upload(recs: list[dict], blobs: dict, mark: Mark | None) -> int:
        if mark is None:
            return client.upload(recs, blobs)["new"]
        # 书签和这批记录在服务器上同时生效：要么都记下，要么都没记
        box = {"uidvalidity": validity, "last_uid": mark.done, **mark.more(), **({"lost": mark.lost} if mark.lost else {})}
        new = client.upload(recs, blobs, cursors={source: {"mailboxes": {**boxes, mailbox: box}}})["new"]
        boxes[mailbox] = box
        return new

    st = boxes.get(mailbox) or {"uidvalidity": 0, "last_uid": 0}
    mark, validity = Mark.load(st["last_uid"], st, st.get("lost", {})), st["uidvalidity"]
    try:
        if (now := select()) != validity:
            # 文件夹被重建过，以前的 UID 全部作废，从头取（取过的内容一样，不会多出来）
            mark, validity = Mark(lost=mark.lost), now
        found = search(f"{mark.ahead + 1}:*")       # “n:*” 至少会给最后一封，哪怕它不到 n
    except (NotNow, imaplib.IMAP4.error, OSError) as e:
        why = hung(e) if isinstance(e, (imaplib.IMAP4.abort, OSError)) else e
        if (halted := mark.halt(mark.ahead + 1, said(why))) != mark:
            upload([], {}, halted)
        raise why

    def after(uid: int) -> dict[int, int]:
        i = bisect_right(found, uid)
        return {u: u for u in found[i:i + CHUNK]}

    return drain(mark, what=mailbox, after=after, again=lambda uid: {u: u for u in search(str(uid))},
                 take=take, upload=upload, alive=alive, ledger=lambda: client.exchange([source]))


def mail_source() -> str:
    """来源编号，只认 MAIL_SOURCE。没写就停：不登录、不问书签、不送。照 IMAP_USER 拼的（没有它就是 mail:import）会跟着设置变，
    那个编号收没收过、收了几封，都证明不了它就是这个邮箱原来的编号；拼错了，按原来的编号删掉的信又会收进来。"""
    if source := os.environ.get("MAIL_SOURCE", "").strip():
        return source
    raise SystemExit("没有写 MAIL_SOURCE，没有收信。登录名会换，不能照它认是哪个邮箱。在 .env 里写明来源编号再来：\n"
                     "  以前收过，换过邮箱地址、登录名，或者去掉过 IMAP_USER：MAIL_SOURCE 写原来的来源编号，以前删掉的、不准的才都还在，也从原来的地方接着收。\n"
                     "    从没写过它的，原来的编号是 mail:<原来的 IMAP_USER>；local-helper status 列着收过的来源\n"
                     f"  以前收过，这些从没换过：MAIL_SOURCE=mail:{os.environ.get('IMAP_USER', 'import')}\n"
                     "  真是第一次收，或者是另一个邮箱：定一个没用过的，例如 mail:you@example.com，以后不改")


def run_imap(client: Client, source: str) -> None:
    host, user = os.environ["IMAP_HOST"], os.environ["IMAP_USER"]
    password = os.environ["IMAP_PASSWORD"]
    port = int(os.environ.get("IMAP_PORT", "993"))
    mailboxes = [m.strip() for m in os.environ.get("IMAP_MAILBOXES", "INBOX").split(",") if m.strip()]
    poll = int(os.environ.get("IMAP_POLL_SECONDS", "300"))

    def connect() -> imaplib.IMAP4:
        # 要核对证书：imaplib 自己默认不核对，密码会交给冒充邮箱的
        imap = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        try:
            imap.login(user, password)
        except (imaplib.IMAP4.error, OSError) as e:
            with contextlib.suppress(OSError):
                imap.shutdown()
            if isinstance(e, (imaplib.IMAP4.abort, OSError)) or _BUSY_RE.search(str(e)):
                raise
            raise SystemExit(f"邮箱不让登录：{e}。检查 IMAP_USER、IMAP_PASSWORD（多数邮箱要用应用专用密码）") from None
        return imap

    while True:
        try:
            before = saved_bookmark(client.exchange([source]), source).get("mailboxes") or {}
            if (boxes := {k: v for k, v in before.items() if k in mailboxes}) != before:
                client.upload([], {}, cursors={source: {"mailboxes": boxes}})       # 不收了的文件夹（名字写错的）不留：不然 status 一直说它停住了
            imap = Imap(connect)
            try:
                for box in mailboxes:
                    try:
                        n = sync_mailbox(imap, client, source, box, boxes)
                        log.info("%s：新增 %d 封，已取到 UID %d", box, n, boxes.get(box, {}).get("last_uid", 0))
                    except imaplib.IMAP4.abort:                     # 重连不上：这一轮到此为止
                        raise
                    except (NotNow, imaplib.IMAP4.error) as e:      # 这一个文件夹的事，别的照取
                        log.warning("%s 这一轮没取成，下一轮从原来的书签再来：%s", box, said(e))
            finally:
                imap.close()
        except (imaplib.IMAP4.error, OSError) as e:
            log.warning("邮箱连接出错，稍后重试：%s", said(e))
        except Exception as e:  # noqa: BLE001
            if not temporary(e):
                raise
            log.warning("local-helper 暂时连不上，稍后重试：%s", said(e))
        time.sleep(poll)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if not argv or argv[0] not in ("imap", "dir") or (argv[0] == "dir" and len(argv) != 2):
        print(__doc__)
        return 2
    source = mail_source()
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    if argv[0] == "dir":
        print(f"新增 {import_dir(client, argv[1], source)} 封")
    else:
        run_imap(client, source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
