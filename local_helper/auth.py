"""设备、令牌、配对码。服务器只保存令牌和配对码的指纹，不保存原文。"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from psycopg import Connection

from .ingest import sha256_hex

VALID_SCOPES = {"write", "read", "chat", "admin", "tools:read", "tools:write"}   # chat：问秘书（会把换了代号的问题和资料发给云端）


def _check_scopes(scopes: list[str]) -> list[str]:
    scopes = sorted(set(scopes))
    if not scopes or not set(scopes) <= VALID_SCOPES:
        raise ValueError(f"权限只能是 {sorted(VALID_SCOPES)} 的组合")
    return scopes


def create_device(conn: Connection, name: str, platform: str) -> str:
    device_id = "dev_" + secrets.token_hex(8)
    conn.execute("INSERT INTO devices (device_id, name, platform) VALUES (%s, %s, %s)",
                 (device_id, name[:200], platform[:50]))
    return device_id


def create_token(conn: Connection, device_id: str, scopes: list[str]) -> str:
    token = "lh_" + secrets.token_urlsafe(32)
    conn.execute("INSERT INTO tokens (token_sha256, device_id, scopes) VALUES (%s, %s, %s)",
                 (sha256_hex(token.encode()), device_id, _check_scopes(scopes)))
    return token


def create_pair_code(conn: Connection, scopes: list[str], ttl_minutes: int = 15) -> tuple[str, datetime]:
    code = "-".join(secrets.token_hex(2) for _ in range(3))      # 例：3fa1-09bc-77de
    expires = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    conn.execute("INSERT INTO pair_codes (code_sha256, scopes, expires_at) VALUES (%s, %s, %s)",
                 (sha256_hex(code.encode()), _check_scopes(scopes), expires))
    return code, expires


def redeem_pair_code(conn: Connection, code: str, name: str, platform: str) -> dict | None:
    """用一次性配对码换设备编号和令牌。码不对、过期或用过，返回 None。"""
    with conn.transaction():
        row = conn.execute(
            "SELECT scopes FROM pair_codes WHERE code_sha256 = %s AND used_at IS NULL"
            " AND expires_at > now() FOR UPDATE", (sha256_hex(code.strip().encode()),)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE pair_codes SET used_at = now() WHERE code_sha256 = %s",
                     (sha256_hex(code.strip().encode()),))
        device_id = create_device(conn, name, platform)
        token = create_token(conn, device_id, row["scopes"])
        return {"device_id": device_id, "token": token, "scopes": row["scopes"]}


def lookup_token(conn: Connection, token: str, *, lock: bool = False) -> dict | None:
    """lock：查到的，到这次事务结束都作数，正好这时来的吊销等它结束。先锁设备、再锁令牌，和 revoke_device 一样：反着会互相等死。"""
    return conn.execute(
        "SELECT t.device_id, t.scopes FROM tokens t JOIN devices d USING (device_id)"
        " WHERE t.token_sha256 = %s AND t.revoked_at IS NULL AND d.revoked_at IS NULL" + (" FOR SHARE OF d, t" if lock else ""),
        (sha256_hex(token.encode()),)).fetchone()


class NoDevice(ValueError):
    """没有这台设备。文字里列着现有的，直接给人看。"""


def revoke_device(conn: Connection, device_id: str) -> str:
    """吊销一台设备，不管是采集端还是秘书 App（local-helper revoke 和 local-helper secretary revoke 走的都是这里）：
    令牌作废；App 的推送令牌作废；通知正在跑的入口（local_helper_secretary 'revoke'），它马上断开这台设备开着的连接。
    返回给人看的一句。没有这台设备（编号抄错了）抛 NoDevice；吊销过的再来一次，时间还是第一次的。"""
    with conn.transaction():
        d = conn.execute("UPDATE devices SET revoked_at = coalesce(revoked_at, now()) WHERE device_id = %s RETURNING name, platform",
                         (device_id,)).fetchone()
        if d is None:
            rows = conn.execute("SELECT device_id, name, platform, revoked_at FROM devices d WHERE sign_pub IS NOT NULL"
                                " OR EXISTS (SELECT 1 FROM tokens t WHERE t.device_id = d.device_id) ORDER BY created_at").fetchall()
            raise NoDevice(f"没有 {device_id} 这台设备，什么都没改。现有的：\n" + "\n".join(
                f"  {r['device_id']}  {r['name']}  {r['platform']}  {'已吊销' if r['revoked_at'] else '在用'}" for r in rows))
        conn.execute("UPDATE tokens SET revoked_at = now() WHERE device_id = %s AND revoked_at IS NULL", (device_id,))
        conn.execute("UPDATE push_tokens SET invalid_at = now(), reason = 'revoked' WHERE device_id = %s"
                     " AND invalid_at IS NULL", (device_id,))
        conn.execute("NOTIFY local_helper_secretary, 'revoke'")
    return f"吊销了 {device_id}（{d['name']}，{d['platform']}）：令牌、推送令牌作废，以后的请求被拒，开着的连接由入口马上断开"
