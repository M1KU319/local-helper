"""手动记一笔、更正一笔。本人在这台 Mac 上运行一次送一条，没有常驻、没有定时。

  python -m collectors.manual note [标签]        正文从标准输入来
  python -m collectors.manual correction 编号    正文从标准输入来，编号是要更正的那条（记的时候打出来的 ext_id）

环境变量 LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN 都要写明，没有默认的，也不读 .env。令牌要有 write 权限，
来源 mac:manual 要已经允许采集和保留（docs/authorization.md）。
地址只能是 https（核对证书），或者这台 Mac 自己的 http（localhost、127.0.0.1、[::1]）；里面不能写用户名、密码、? 和 #。
那头要转到别的地址去，不跟，算没收下。前一遍可能已经送到、再送才说不收的，不算没收下：说不知道，编号打出来。

正文不从命令行参数收：别的进程看得见。去掉末尾一个换行，别的原样送。标签是自己认的一行字，写的是网址也不去取。
记下的不能改，要改就写一条更正，原来那条还在；更正写错了，对着原来那条再写一条。只能更正同一台设备记的。
打出来的只有编号和收没收下；正文、服务器回答的原文都不打、不写日志。
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from ipaddress import ip_address
from uuid import uuid4

import httpx

from local_helper.capture import CORRECTION, MAX_TEXT, NOTE, validate
from local_helper.client import Client, UploadError, receipt_counts, temporary

SOURCE = "mac:manual"
MAX_BYTES = 4 * MAX_TEXT + 2        # 一个字最多 4 字节，末尾一个 \r\n
WAITS = (1, 3)                      # 秒。没送到，隔这么久再送
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout)       # 没连上，正文肯定没送出去
WHY = {401: "令牌不对", 403: "没有允许 mac:manual 采集、保留，或者令牌没有 write 权限",
       422: "总账不收。更正的话，编号要是这台设备记的、没删掉的一条"}
MOVED = "那头要转到别的地址去，不跟：LOCAL_HELPER_URL 直接写最后那个地址"


class Unsure(Exception):
    """前面有一遍可能已经收下，再送时说不收：那只说这一遍。只带 HTTP 状态，不带回答的原文。"""


def _loopback(host: str) -> bool:
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


def _stay(r: httpx.Response) -> None:
    if 300 <= r.status_code < 400:
        raise UploadError(r.status_code, None)


def connect(url: str, token: str) -> Client:
    """照写明的地址做一个 Client，这时还不连。地址不对：ValueError，不带地址（里面可能写着密码）。"""
    try:
        u = httpx.URL(url)
        ok = bool(u.host) and (u.scheme == "https" or u.scheme == "http" and _loopback(u.host)) and (u.port is None or 0 < u.port < 65536)
    except (httpx.InvalidURL, ValueError):      # 国际域名写错了抛的是 UnicodeError
        ok = False
    if not ok or not set(url).isdisjoint("@?#\\"):      # 看原样写的：空的用户名、空的 ?，URL 里看不出来
        raise ValueError("LOCAL_HELPER_URL 只能是 https，或者这台 Mac 自己的 http，不带用户名、密码、? 和 #")
    return Client(token=token, http=httpx.Client(base_url=u, timeout=120, trust_env=False, follow_redirects=False, event_hooks={"response": [_stay]}))


def make(kind: str, raw: bytes, link: str | None, now: datetime) -> dict:
    """标准输入的字节 → 一条记录，编号是新的。不对：ValueError，不带内容。now 带时区。"""
    if len(raw) > MAX_BYTES:
        raise ValueError("正文太长")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("正文不是 UTF-8") from None
    at = int(now.timestamp() * 1000)
    payload = {"text": text.removesuffix("\n").removesuffix("\r")}
    if link is not None:
        payload["target" if kind == CORRECTION else "ref"] = link
    record = {"source": SOURCE, "kind": kind, "ext_id": str(uuid4()), "t_event_ms": at, "t_captured_ms": at,
              "tz_offset_min": int(now.utcoffset().total_seconds() // 60), "payload": payload}
    validate(record)
    return record


def send(client: Client, record: dict) -> dict:
    """没送到、回答丢在路上：同一条原样再送，总账认得，不会成两条。
    前面有一遍可能送到了，以后只有回执说了算；别的回答都是 Unsure。"""
    maybe = False
    for wait in (*WAITS, None):
        try:
            return client.upload([record])
        except (httpx.HTTPError, UploadError) as e:
            if wait is None or not temporary(e):
                if maybe and isinstance(e, UploadError):
                    raise Unsure(f"HTTP {e.status}") from None
                raise
            maybe = maybe or not isinstance(e, NOT_SENT)
        time.sleep(wait)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    kind = {"note": NOTE, "correction": CORRECTION}.get(argv[0]) if argv else None
    if kind is None or len(argv) > 2 or (kind == CORRECTION and len(argv) != 2):
        print(__doc__)
        return 2
    url, token = os.environ.get("LOCAL_HELPER_URL"), os.environ.get("LOCAL_HELPER_TOKEN")
    if not url or not token:
        print("要写明环境变量 LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN", file=sys.stderr)
        return 2
    try:
        client = connect(url, token)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        record = make(kind, sys.stdin.buffer.read(MAX_BYTES + 1), argv[1] if len(argv) == 2 else None, datetime.now().astimezone())
    except ValueError as e:
        print(f"没送：{e}", file=sys.stderr)
        return 1
    try:
        got, why = receipt_counts(send(client, record), 1), "回执对不上"
    except Unsure as e:
        got, why = None, str(e)
    except UploadError as e:
        if not e.retryable:             # 回答的原文不打：地址写错了，那头可能把正文抄回来
            print(f"没收下（HTTP {e.status}）。{MOVED if 300 <= e.status < 400 else WHY.get(e.status, '')}", file=sys.stderr)
            return 1
        got, why = None, f"HTTP {e.status}"
    except (httpx.HTTPError, ValueError, RecursionError) as e:      # 后两样：回答不是 JSON，或者套得太深
        got, why = None, type(e).__name__
    if got is None:
        print(f"不知道收下没有（{why}），编号是 {record['ext_id']}。再运行一次会另记一条，先看看总账里有没有它", file=sys.stderr)
        return 1
    print(json.dumps({"ext_id": record["ext_id"], **got}))
    if got["refused"]:
        print("没留下：它落在本人删过的范围里", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
