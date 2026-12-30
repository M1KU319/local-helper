"""配对的内容（docs/protocol.md，历史章节编号见该页的旧协议链接）：一次性的码，加上这台 Mac 的公钥和地址，一行 JSON。

两处要它：命令 local-helper secretary pair（画成给 iPhone 扫的二维码），和 pair.sock：入口另听的一个 Unix 套接字，
同一台 Mac 上的 App 连上来，写给它一行就关。谁连得上由文件系统管：目录 700、套接字 600，只有本用户。
不做成 8091 上的接口：经隧道来的请求也是从 127.0.0.1 进来的，做成接口等于公网上谁都能来要配对码。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from .. import auth
from ..config import Settings
from . import wire
from .keys import Keys

# 配对码上的记号：这个码是配 App 的，不是 8090 上换令牌的。名字是老的，现在不准任何聊天；配好的设备能送什么只看 server.ACCEPTS
SCOPE = "chat"
MINUTES = 15
log = logging.getLogger("local_helper.secretary")


def invite(pool, s: Settings, keys: Keys) -> str:
    """生成一个配对码（15 分钟、一次性），返回配对的那一行。push_keys 永远是空的：推送去掉了，装着的 App 读这一行时还要有这一项。"""
    with pool.connection() as conn:
        code, expires = auth.create_pair_code(conn, [SCOPE], MINUTES)
    return json.dumps({"lh_pair": 1, "url": s.secretary_url or "", "local": s.secretary_local_url, "code": code,
                       "ohttp_keys": wire.b64(keys.ohttp_keys()), "push_keys": [],
                       "exp_ms": int(expires.timestamp() * 1000)}, ensure_ascii=False, separators=(",", ":"))


async def listen(pool, s: Settings, keys: Keys) -> asyncio.Server:
    """听 s.pair_socket。上次没删干净的由 start_unix_server 换掉，关掉时由它删（Python 3.13 起）。"""
    path = Path(s.pair_socket)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)                       # 先收紧目录再听：套接字改成 600 之前别的用户也进不来

    async def give(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            writer.write((await asyncio.to_thread(invite, pool, s, keys)).encode())
            log.info("从 pair.sock 给了一份配对的内容")
        finally:
            writer.close()

    server = await asyncio.start_unix_server(give, path)
    os.chmod(path, 0o600)
    return server
