"""local-helper secretary …：秘书 App 的入口在 Mac 上的命令（docs/秘书后台.md）。

  pair                              生成配对码：终端里画二维码，下面打出同样内容的一行（Mac 版 App 粘贴它）
  devices                           列出配对过的设备
  revoke dev_…                      吊销：之后的请求被拒、开着的连接马上断、推送令牌作废
  reset-keys                        怀疑私钥泄露：删掉入口的全部钥匙、生成新的，所有设备要重新配对
  push-test                         让入口给所有 iPhone 发一条测试推送，打出 Apple 的回答
  remind (--at 时刻 | --in 10m) [--tz 时区] [-c 对话] 文字
                                    建一条提醒：到点入口在那个对话里发一条主动消息、推送（不给 -c 就发在“秘书”对话）
吊销、换钥匙、测试推送经数据库通知（local_helper_secretary）交给正在跑的入口。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import segno

from .. import auth
from ..blobstore import make_blobstore
from ..config import Settings
from ..db import make_pool
from . import CONVERSATION, INBOX, INBOX_TITLE, LOCAL_URL, PUSH_SENT, REMINDER, SERVER, SOURCE, ledger, wire
from .keys import Keys


def local_zone() -> str:
    """这台 Mac 的时区名（/etc/localtime 指向的 zoneinfo 文件）。"""
    return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]


def pair(pool, s: Settings, out=sys.stdout) -> dict:
    keys = Keys(s.secretary_dir)
    if not keys.ohttp:
        keys.rotate()                                  # 入口还没起过：先生成（入口起来时读同一个目录）
    with pool.connection() as conn:
        code, expires = auth.create_pair_code(conn, ["chat"], 15)
    invite = {"lh_pair": 1, "url": s.secretary_url or "", "local": LOCAL_URL, "code": code,
              "ohttp_keys": wire.b64(keys.ohttp_keys()), "push_keys": keys.push_keys(),
              "exp_ms": int(expires.timestamp() * 1000)}
    line = json.dumps(invite, ensure_ascii=False, separators=(",", ":"))
    segno.make(line, error="l").terminal(out=out, compact=True)
    print(line, file=out)
    print(f"15 分钟内有效（到 {expires.astimezone():%H:%M}），只能用一次。iPhone：在 App 里扫码。"
          "Mac 版 App：把上面那一行粘进去。", file=out)
    if not s.secretary_url:
        print("外部地址还没配（.env 的 LOCAL_HELPER_SECRETARY_URL）：二维码里的 url 是空的，"
              "iPhone 要等 Cloudflare 隧道接好后重新生成再扫。", file=out)
    return invite


def devices(pool, out=sys.stdout) -> None:
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT d.device_id, d.name, d.platform, d.created_at, d.last_seen_at, d.app_version, d.os_version,"
            " d.revoked_at, t.env FROM devices d LEFT JOIN push_tokens t ON t.device_id = d.device_id"
            " AND t.invalid_at IS NULL WHERE d.sign_pub IS NOT NULL ORDER BY d.created_at").fetchall()
    if not rows:
        print("还没有配对过的设备", file=out)
    for r in rows:
        seen = f"{r['last_seen_at'].astimezone():%Y-%m-%d %H:%M}" if r["last_seen_at"] else "—"
        state = f"已吊销 {r['revoked_at'].astimezone():%Y-%m-%d %H:%M}" if r["revoked_at"] else "在用"
        print(f"{r['device_id']}  {r['name']}  {r['platform']}  配对 {r['created_at'].astimezone():%Y-%m-%d %H:%M}"
              f"  最近 {seen}  {r['app_version'] or '—'} / {r['os_version'] or '—'}  推送 {r['env'] or '—'}  {state}",
              file=out)


def revoke(pool, device_id: str) -> bool:
    with pool.connection() as conn, conn.transaction():
        if not conn.execute("SELECT 1 FROM devices WHERE device_id = %s AND sign_pub IS NOT NULL", (device_id,)).fetchone():
            return False
        auth.revoke_device(conn, device_id)
        conn.execute("UPDATE push_tokens SET invalid_at = now(), reason = 'revoked' WHERE device_id = %s"
                     " AND invalid_at IS NULL", (device_id,))
        conn.execute("NOTIFY local_helper_secretary, 'revoke'")
    return True


def reset_keys(pool, s: Settings) -> Keys:
    keys = Keys(s.secretary_dir)
    keys.reset()
    with pool.connection() as conn:
        conn.execute("NOTIFY local_helper_secretary, 'keys'")
    return keys


def push_test(pool, s: Settings, *, wait: float = 20.0, out=sys.stdout) -> int:
    """让正在跑的入口发（JWT 和 HTTP/2 连接都在入口里），这里等 push.sent 的记录、打出 Apple 的回答。"""
    if not (s.apns_team_id and s.apns_topic and (s.apns_key_id_sandbox or s.apns_key_id_production)):
        print("没配 APNs：.env 里填 LOCAL_HELPER_APNS_TEAM_ID、LOCAL_HELPER_APNS_TOPIC、"
              "LOCAL_HELPER_APNS_KEY_ID_SANDBOX、LOCAL_HELPER_APNS_KEY_FILE_SANDBOX，再重启入口", file=out)
        return 1
    with pool.connection() as conn:
        targets = [r["device_id"] for r in conn.execute(
            "SELECT DISTINCT d.device_id FROM devices d JOIN push_tokens t ON t.device_id = d.device_id"
            " AND t.invalid_at IS NULL WHERE d.platform = 'ios' AND d.revoked_at IS NULL AND d.push_pub IS NOT NULL")]
        if not targets:
            print("没有登记了推送令牌的 iPhone：在 iPhone 上打开 App、允许通知", file=out)
            return 1
        mid = f"push-test-{uuid.uuid4()}"
        conn.execute("SELECT pg_notify('local_helper_secretary', %s)", (f"push-test:{mid}",))
    print(f"让入口发给 {len(targets)} 台 iPhone：{', '.join(targets)}", file=out)
    shown, ok, deadline = 0, set(), time.monotonic() + wait
    while time.monotonic() < deadline and ok != set(targets):
        with pool.connection() as conn:
            rows = conn.execute("SELECT payload FROM records WHERE source_id = %s AND kind = %s"
                                " AND payload->>'message_id' = %s ORDER BY seq", (SOURCE, PUSH_SENT, mid)).fetchall()
        for r in rows[shown:]:
            p = r["payload"]
            print(f"{p['device_id']}（{p['env']}，推送钥匙 {p['k']}）：Apple 回 {p['status']} {p['reason'] or ''}", file=out)
            if p["status"] == 200:
                ok.add(p["device_id"])
        shown = len(rows)
        time.sleep(0.3)
    if ok == set(targets):
        print("都发出去了：锁屏上应当显示解开的“这是一条测试推送。”", file=out)
        return 0
    if not shown:
        print(f"{wait:.0f} 秒内没有结果：入口在跑吗？（launchctl list | grep local-helper.secretary）", file=out)
    return 1


def parse_in(text: str) -> timedelta:
    m = re.fullmatch(r"([0-9]+)([smhd])", text)
    if not m:
        raise ValueError("--in 写成 90s、10m、2h、1d")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m[2]]
    return timedelta(**{unit: int(m[1])})


def remind(pool, s: Settings, text: str, *, at: str | None = None, within: str | None = None, tz: str | None = None,
           conversation: str | None = None) -> dict:
    """建一条提醒（记在入口 dev_secretary 名下）。at 是 tz 这个时区的本地时刻（2026-12-10T09:00）。"""
    tz = tz or local_zone()
    due = (datetime.now(timezone.utc) + parse_in(within) if within
           else datetime.fromisoformat(at).replace(tzinfo=ZoneInfo(tz)))
    conv, t = conversation or INBOX, ledger.now_ms()
    rid = str(uuid.uuid4())
    payload = {"reminder_id": rid, "conversation_id": conv, "text": text, "due_ms": int(due.timestamp() * 1000),
               "tz": tz, "status": "active", "fired_ms": None, "turn": None, "created_ms": t}
    with pool.connection() as conn:
        recs = []
        if ledger.head(conn, CONVERSATION, conv) is None:
            if conv != INBOX:
                raise ValueError(f"没有这个对话：{conv}")
            recs.append(ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": INBOX_TITLE}, t))
        recs.append(ledger.record(REMINDER, rid, payload, t))
        ledger.append(conn, make_blobstore(s), SERVER, recs, s.max_batch_bytes)
    return payload


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="local-helper secretary", description="秘书 App 的入口")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pair", help="生成配对码和二维码")
    sub.add_parser("devices", help="列出配对过的设备")
    p = sub.add_parser("revoke", help="吊销一台设备")
    p.add_argument("device_id")
    sub.add_parser("reset-keys", help="删掉入口的全部钥匙、生成新的（所有设备重新配对）")
    sub.add_parser("push-test", help="给所有 iPhone 发一条测试推送")
    p = sub.add_parser("remind", help="建一条提醒")
    when = p.add_mutually_exclusive_group(required=True)
    when.add_argument("--at", help="本地时刻，如 2026-12-10T09:00")
    when.add_argument("--in", dest="within", help="过多久：90s、10m、2h、1d")
    p.add_argument("--tz", help="时区，默认这台 Mac 的")
    p.add_argument("-c", "--conversation", help="发在哪个对话；不给就发在“秘书”对话")
    p.add_argument("text", nargs="+")
    args = ap.parse_args(argv)

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=2)
    try:
        if args.cmd == "pair":
            pair(pool, s)
        elif args.cmd == "devices":
            devices(pool)
        elif args.cmd == "revoke":
            if not revoke(pool, args.device_id):
                print(f"没有这台 App 设备：{args.device_id}")
                return 1
            print(f"已吊销 {args.device_id}：之后的请求被拒，开着的连接已断开，推送令牌作废")
        elif args.cmd == "reset-keys":
            keys = reset_keys(pool, s)
            print(f"换好了：网关钥匙 {keys.ohttp[0].id}，推送发件钥匙 {keys.push[0].id}。所有设备要重新配对"
                  "（local-helper secretary pair）")
        elif args.cmd == "push-test":
            return push_test(pool, s)
        elif args.cmd == "remind":
            r = remind(pool, s, " ".join(args.text), at=args.at, within=args.within, tz=args.tz,
                       conversation=args.conversation)
            due = datetime.fromtimestamp(r["due_ms"] / 1000, ZoneInfo(r["tz"]))
            print(f"建好了提醒 {r['reminder_id']}：{due:%Y-%m-%d %H:%M:%S}（{r['tz']}）{r['text']}")
    finally:
        pool.close()
    return 0
