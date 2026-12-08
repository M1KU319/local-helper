"""邮件采集器：把邮箱里的每封邮件原样取回来，送进 local-helper。

  python -m collectors.imap_mail imap        持续从邮箱取新邮件（只读，不改邮箱里的任何状态）
  python -m collectors.imap_mail dir 文件夹   导入一个文件夹里的 .eml 文件（补历史用）

环境变量：
  LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN        服务器地址和一个有 write 权限的令牌
  IMAP_HOST、IMAP_PORT（默认 993）、IMAP_USER、IMAP_PASSWORD
  IMAP_MAILBOXES（默认 INBOX，多个用逗号分隔）、IMAP_POLL_SECONDS（默认 300）
  MAIL_SOURCE（默认 mail:<IMAP_USER>）

采集器只做一件事：整封邮件的原始字节作为文件上传，另写一条 kind=email 的记录指向它。
解析、检索、提取都在服务器上做，以后改解析方式不用重新收信。
“取到哪儿了”的书签（每个邮箱文件夹的 UIDVALIDITY 和最后一个 UID）由服务器保管。
"""

from __future__ import annotations

import hashlib
import imaplib
import logging
import os
import re
import sys
import time
from datetime import timezone
from email.parser import BytesHeaderParser
from email.policy import default as default_policy
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterator

from local_helper.client import Client, UploadError

log = logging.getLogger("collectors.imap_mail")
CHUNK = 20
_UID_RE = re.compile(rb"\bUID (\d+)")
_DATE_RE = re.compile(rb'INTERNALDATE "[^"]+"')


def email_to_record(raw: bytes, source: str, received_ms: int | None = None) -> tuple[dict, dict]:
    """一封原始邮件 →（一条记录，它引用的文件）。同一封信从不同文件夹取到，结果完全相同。"""
    sha = hashlib.sha256(raw).hexdigest()
    headers = BytesHeaderParser(policy=default_policy).parsebytes(raw)
    message_id = str(headers.get("Message-ID") or "").strip()
    t_ms = None
    try:
        if headers.get("Date"):
            dt = parsedate_to_datetime(str(headers["Date"]))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            t_ms = int(dt.timestamp() * 1000)
    except (TypeError, ValueError):
        t_ms = None
    if t_ms is None:
        t_ms = received_ms or int(time.time() * 1000)

    payload = {k: str(headers[h]) for k, h in
               (("subject", "Subject"), ("from", "From"), ("to", "To"), ("cc", "Cc"), ("date", "Date"))
               if headers.get(h)}
    payload["size"] = len(raw)
    rec = {
        "source": source, "kind": "email", "ext_id": message_id or sha, "t_event_ms": t_ms,
        "payload": payload,
        "blobs": [{"sha256": sha, "role": "original", "mime": "message/rfc822"}],
    }
    return rec, {sha: (raw, "message/rfc822")}


def import_dir(client: Client, folder: str, source: str) -> int:
    """导入文件夹里的全部 .eml。可以反复执行，已经有的不会重复。"""
    paths = sorted(Path(folder).rglob("*.eml"))
    total = 0
    for i in range(0, len(paths), CHUNK):
        recs, blobs = [], {}
        for p in paths[i : i + CHUNK]:
            rec, b = email_to_record(p.read_bytes(), source, int(p.stat().st_mtime * 1000))
            recs.append(rec)
            blobs.update(b)
        out = client.upload(recs, blobs)
        total += out["new"]
        log.info("已处理 %d/%d 封，新增 %d", min(i + CHUNK, len(paths)), len(paths), total)
    return total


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


def sync_mailbox(imap, client: Client, source: str, mailbox: str, boxes: dict) -> int:
    """取一个文件夹里的新邮件。boxes 是各文件夹的书签 {文件夹: {uidvalidity, last_uid}}，会被原地更新。"""
    typ, _ = imap.select(f'"{mailbox}"', readonly=True)
    if typ != "OK":
        raise RuntimeError(f"打不开邮箱文件夹 {mailbox}")
    _typ, resp = imap.response("UIDVALIDITY")
    validity = int(resp[0]) if resp and resp[0] else 0
    st = dict(boxes.get(mailbox) or {})
    if st.get("uidvalidity") != validity:        # 文件夹被重建过：UID 全部作废，从头取
        st = {"uidvalidity": validity, "last_uid": 0}

    _typ, found = imap.uid("search", None, f"UID {st['last_uid'] + 1}:*")
    uids = sorted(int(u) for u in (found[0] or b"").split() if int(u) > st["last_uid"])
    new = 0
    for i in range(0, len(uids), CHUNK):
        chunk = uids[i : i + CHUNK]
        typ, data = imap.uid("fetch", ",".join(map(str, chunk)), "(UID INTERNALDATE BODY.PEEK[])")
        if typ != "OK":
            raise RuntimeError(f"取信失败：{data!r}")
        recs, blobs, top = [], {}, st["last_uid"]
        for uid, received_ms, raw in parse_fetch(data):
            rec, b = email_to_record(raw, source, received_ms)
            recs.append(rec)
            blobs.update(b)
            top = max(top, uid)
        if not recs:
            continue
        # 书签和这批记录在服务器上同时生效：要么都记下，要么都没记
        st = {"uidvalidity": validity, "last_uid": top}
        new += client.upload(recs, blobs, cursors={source: {"mailboxes": {**boxes, mailbox: st}}})["new"]
        boxes[mailbox] = st
    return new


def run_imap(client: Client, source: str) -> None:
    host, user = os.environ["IMAP_HOST"], os.environ["IMAP_USER"]
    password = os.environ["IMAP_PASSWORD"]
    port = int(os.environ.get("IMAP_PORT", "993"))
    mailboxes = [m.strip() for m in os.environ.get("IMAP_MAILBOXES", "INBOX").split(",") if m.strip()]
    poll = int(os.environ.get("IMAP_POLL_SECONDS", "300"))

    while True:
        try:
            saved = (client.exchange([source])["sources"][source] or {}).get("cursor") or {}
            boxes = dict(saved.get("mailboxes") or {})
            imap = imaplib.IMAP4_SSL(host, port)
            try:
                imap.login(user, password)
                for box in mailboxes:
                    n = sync_mailbox(imap, client, source, box, boxes)
                    log.info("%s：新增 %d 封，已取到 UID %d", box, n,
                             (boxes.get(box) or {}).get("last_uid", 0))
            finally:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
        except UploadError as e:
            if not e.retryable:
                raise
            log.warning("服务器暂时不可用，稍后重试：%s", e)
        except (imaplib.IMAP4.error, OSError) as e:
            log.warning("邮箱连接出错，稍后重试：%s", e)
        time.sleep(poll)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if not argv or argv[0] not in ("imap", "dir") or (argv[0] == "dir" and len(argv) != 2):
        print(__doc__)
        return 2
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    source = os.environ.get("MAIL_SOURCE") or f"mail:{os.environ.get('IMAP_USER', 'import')}"
    if argv[0] == "dir":
        print(f"新增 {import_dir(client, argv[1], source)} 封")
    else:
        run_imap(client, source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
