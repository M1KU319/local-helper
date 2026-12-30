"""local-helper secretary …：采集入口在 Mac 上的命令。

  pair                              生成配对码：终端里画给 iPhone 扫的二维码，下面打出同样内容的一行
  devices                           列出配对过的设备
  revoke dev_…                      吊销：之后的请求被拒，办到一半的不给回答，传到一半的录音删掉
  reset-keys                        怀疑私钥泄露：删掉入口的全部钥匙、生成新的，所有设备要重新配对
吊销、换钥匙经数据库通知（local_helper_secretary）交给正在跑的入口。
入口自己这样起：uvicorn --factory local_helper.secretary.server:create_app --host 127.0.0.1 --port 8091 --no-access-log --lifespan on
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

import segno

from .. import auth
from ..config import Settings
from ..db import make_pool
from . import pairing
from .keys import Keys


def pair(pool, s: Settings, out=None) -> dict:
    out = out or sys.stdout
    keys = Keys(s.secretary_dir)
    if not keys.ohttp:
        keys.rotate()                                  # 入口还没起过：先生成（入口起来时读同一个目录）
    line = pairing.invite(pool, s, keys)
    invite = json.loads(line)
    segno.make(line, error="l").terminal(out=out, compact=True)
    print(line, file=out)
    print(f"{pairing.MINUTES} 分钟内有效（到 {datetime.fromtimestamp(invite['exp_ms'] / 1000):%H:%M}），只能用一次。iPhone：在 App 里扫码。", file=out)
    if not s.secretary_url:
        print("外部地址还没配（LOCAL_HELPER_SECRETARY_URL）：二维码里的 url 是空的，iPhone 真机连不上，配好以后重新生成再扫。", file=out)
    return invite


def devices(pool, out=None) -> None:
    out = out or sys.stdout
    with pool.connection() as conn:
        rows = conn.execute("SELECT device_id, name, platform, created_at, last_seen_at, app_version, os_version, revoked_at"
                            " FROM devices WHERE sign_pub IS NOT NULL ORDER BY created_at").fetchall()
    if not rows:
        print("还没有配对过的设备", file=out)
    for r in rows:
        seen = f"{r['last_seen_at'].astimezone():%Y-%m-%d %H:%M}" if r["last_seen_at"] else "—"
        state = f"已吊销 {r['revoked_at'].astimezone():%Y-%m-%d %H:%M}" if r["revoked_at"] else "在用"
        print(f"{r['device_id']}  {r['name']}  {r['platform']}  配对 {r['created_at'].astimezone():%Y-%m-%d %H:%M}"
              f"  最近 {seen}  {r['app_version'] or '—'} / {r['os_version'] or '—'}  {state}", file=out)


def reset_keys(pool, s: Settings) -> Keys:
    keys = Keys(s.secretary_dir)
    keys.reset()
    with pool.connection() as conn:
        conn.execute("NOTIFY local_helper_secretary, 'keys'")
    return keys


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="local-helper secretary", description="采集入口：给 iPhone、Mac App 配对，管配好的设备和钥匙")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pair", help="生成配对码和给 iPhone 扫的二维码")
    sub.add_parser("devices", help="列出配对过的设备")
    p = sub.add_parser("revoke", help="吊销一台设备")
    p.add_argument("device_id")
    sub.add_parser("reset-keys", help="删掉入口的全部钥匙、生成新的（所有设备重新配对）")
    args = ap.parse_args(argv)

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=2)
    try:
        if args.cmd == "pair":
            pair(pool, s)
        elif args.cmd == "devices":
            devices(pool)
        elif args.cmd == "revoke":
            with pool.connection() as conn:
                print(auth.revoke_device(conn, args.device_id))
        else:
            keys = reset_keys(pool, s)
            print(f"换好了：网关钥匙 {keys.ohttp[0].id}。所有设备要重新配对（local-helper secretary pair）")
    except auth.NoDevice as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        pool.close()
    return 0
