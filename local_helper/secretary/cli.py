"""local-helper secretary …：秘书 App 的入口在 Mac 上的命令（docs/秘书后台.md）。

  pair                              生成配对码：终端里画给 iPhone 扫的二维码，下面打出同样内容的一行
  devices                           列出配对过的设备
  revoke dev_…                      吊销：之后的请求被拒、开着的连接马上断、推送令牌作废
  reset-keys                        怀疑私钥泄露：删掉入口的全部钥匙、生成新的，所有设备要重新配对
  push-test                         让入口给所有 iPhone 发一条测试推送，打出 Apple 的回答
  remind (--at 时刻 | --in 10m) [--repeat 规则 [--until 时刻]] [--tz 时区] [-c 对话] 文字
                                    建一条提醒：到点入口在那个对话里发一条主动消息、推送（不给 -c 就发在“秘书”对话）。
                                    --repeat：daily、weekdays、weekly、monthly，或 30s、10m、2h、2d、1w（每隔多久），从第一次起
  beat [--wait 秒]                  让入口马上跑一次心跳（不看时段，每天 3 条的名额照算），打出这一次的结果
  consent [类 on|off|ask]           你本人、家里人的私事发不发云端：列出五类现在的样子；给了类就改：以后都发、不发、每次先问
吊销、换钥匙、测试推送、心跳经数据库通知（local_helper_secretary）交给正在跑的入口。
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

from .. import auth, erase
from ..blobstore import BlobStore
from ..config import Settings
from ..contracts import Conflict
from ..db import make_pool
from . import AUDIT_BEAT, CONVERSATION, INBOX, INBOX_TITLE, PUSH_SENT, REMINDER, SERVER, SOURCE, consent, kernel, ledger, memory, pairing
from .keys import Keys
from .when import cli_repeat, local_zone


def pair(pool, s: Settings, out=sys.stdout) -> dict:
    keys = Keys(s.secretary_dir)
    if not keys.ohttp:
        keys.rotate()                                  # 入口还没起过：先生成（入口起来时读同一个目录）
    line = pairing.invite(pool, s, keys)
    invite = json.loads(line)
    segno.make(line, error="l").terminal(out=out, compact=True)
    print(line, file=out)
    print(f"15 分钟内有效（到 {datetime.fromtimestamp(invite['exp_ms'] / 1000):%H:%M}），只能用一次。iPhone：在 App 里扫码。", file=out)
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
            rows = conn.execute("SELECT payload FROM records WHERE source_id = %s AND kind = %s AND erased_by IS NULL"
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
    m = re.fullmatch(r"([0-9]{1,6})([smhd])", text)
    if not m:
        raise ValueError("--in 写成 90s、10m、2h、1d")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m[2]]
    return timedelta(**{unit: int(m[1])})


def parse_at(text: str, z: ZoneInfo) -> datetime:
    """2026-12-10T09:00：z 的当地时刻。自己写了偏移的（…T09:00+08:00、…Z）是那一刻，换成 z 的钟。"""
    return erase.local_time(text, z).astimezone(z)


def remind(pool, s: Settings, text: str, *, at: str | None = None, within: str | None = None, tz: str | None = None,
           conversation: str | None = None, repeat: str | None = None, until: str | None = None) -> dict:
    """建一条提醒（记在入口 dev_secretary 名下）。at、until 见 parse_at。
    within 是真的过了这么久：在 UTC 上加，夏令时换钟那一夜也不多不少。
    repeat：重复的规则（when.cli_repeat），第一次就是 at 或 within。"""
    tz = tz or local_zone()
    z = ZoneInfo(tz)
    due = (datetime.now(timezone.utc) + parse_in(within)).astimezone(z) if within else parse_at(at, z)
    due = due.replace(microsecond=0)
    conv, t = conversation or INBOX, ledger.now_ms()
    rid = str(uuid.uuid4())
    typed = consent.Typed(REMINDER, rid)                       # 提醒的字是他打的
    payload = {"reminder_id": rid, "conversation_id": conv, "text": text, "due_ms": int(due.timestamp() * 1000),
               "tz": tz, "status": "active", "fired_ms": None, "turn": None, "created_ms": t, "origin": "asked",
               "repeat": repeat and cli_repeat(repeat, due, until and parse_at(until, z)), "seen": consent.pack({typed})}
    with pool.connection() as conn, memory.writing(conn):
        recs = []
        if ledger.head(conn, CONVERSATION, conv) is None:
            if conv != INBOX:
                raise ValueError(f"没有这个对话：{conv}")
            recs.append(ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": INBOX_TITLE}, t))
        recs.append(ledger.record(REMINDER, rid, payload, t))
        blobs = BlobStore(s.blob_dir)
        kernel.background(conn, blobs, recs, s.max_batch_bytes)
        consent.typed(conn, blobs, s.max_batch_bytes, typed)
    return payload


def beat(pool, *, wait: float = 300.0, out=sys.stdout) -> int:
    """让正在跑的入口马上跑一次心跳（JWT、到 Apple 的连接、系统检查的记性都在入口里），等它写下这一次的 audit.beat，打出来。"""
    bid = f"command-{uuid.uuid4()}"
    with pool.connection() as conn:
        conn.execute("SELECT pg_notify('local_helper_secretary', %s)", (f"beat:{bid}",))
    print("让入口跑一次心跳（不看时段，名额照算）……", file=out, flush=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        with pool.connection() as conn:
            r = conn.execute("SELECT payload FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                             " AND erased_by IS NULL",
                             (SOURCE, AUDIT_BEAT, bid)).fetchone()
        if r:
            print(beat_text(r["payload"]), file=out)
            return 0
        time.sleep(0.5)
    print(f"{wait:.0f} 秒内没有结果：入口在跑吗？（launchctl list | grep local-helper.secretary）", file=out)
    return 1


def beat_text(b: dict) -> str:
    f, h, c = b["followups"], b["health"], b["checklist"]
    held = f["due"] - f["sent"] - f["done"] - f["skipped"] - f["errors"]
    lines = [f"心跳跑完了，用了 {b['took_ms'] / 1000:.1f} 秒。",
             f"到点的跟进：{f['due']} 条；发了 {f['sent']} 条，悄悄完成 {f['done']} 条"
             + (f"，名额不够留到明天 {held} 条" if held else "") + (f"，出错 {f['errors']} 条" if f["errors"] else "") + "。"]
    if not (h["told"] or h["known"] or h["fixed"] or h["watching"]):
        lines.append("系统检查：没发现问题。")
    for x in h["told"]:
        lines.append(f"系统检查，这次说了：{x['text']}")
    for x in h["known"]:
        lines.append(f"系统检查，说过了（不再说）：{x['text']}")
    for x in h["fixed"]:
        lines.append(f"系统检查，好了：{x['text']}")
    if h["watching"]:
        lines.append(f"系统检查，看到了、连着 25 分钟都在才说：{'、'.join(h['watching'])}")
    lines.append(f"检查清单：{c['error']}，这次整份没看。" if c["error"] else
                 f"检查清单：共 {c['items']} 条，这次到了该看的 {c['checked']} 条，说了 {c['told']} 条。")
    lr, lim = b["learn"], b["limits"]
    lines.append(f"学你改过的：这次起草了 {lr['asked']} 条“以后都这样吗”，发出 {lr['sent']} 条"
                 + ("；发了上周的数" if lr["weekly"] else "") + "。")
    lines.append(f"今天还能说 {b['left']} 条（跟进、清单、“以后都这样吗”合起来每天 {lim['daily']} 条"
                 + ("，按你的习惯" if lim["daily_habit"] else "") + "；明说的提醒、出问题的消息、每周的数、问一个名字是不是隐私的不算）。")
    return "\n".join(lines)


SENDS = {"on": True, "off": False, "ask": None}


def sends(pool, s: Settings, topic: str | None, how: str | None) -> None:
    """列出五类发不发云端；给了 topic、how 先改那一类。"""
    if topic:
        files = memory.Files(pool, BlobStore(s.blob_dir), s.max_batch_bytes, Path(s.about_me), Path(s.habits),
                             failed=lambda e: print(f"授权改好了；记住的事那两个文件没写成（{type(e).__name__}），秘书下次读回时再写"))
        consent.choose(files, topic, SENDS[how], {"by": "cli"}, "你用命令行改的")
    with pool.connection() as conn:
        for x in consent.now(conn).values():
            state = x["wait"] or {True: "以后都发", False: "不发", None: "每次先问"}[x["send"]]
            when = f"{datetime.fromtimestamp(x['changed_ms'] / 1000):%Y-%m-%d %H:%M}  {x['why']}" if x["changed_ms"] else "没定过"
            print(f"{x['topic']:<7} {x['name']}：{state}  {when}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="local-helper secretary", description="秘书 App 的入口")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pair", help="生成配对码和给 iPhone 扫的二维码")
    sub.add_parser("devices", help="列出配对过的设备")
    p = sub.add_parser("revoke", help="吊销一台设备")
    p.add_argument("device_id")
    sub.add_parser("reset-keys", help="删掉入口的全部钥匙、生成新的（所有设备重新配对）")
    sub.add_parser("push-test", help="给所有 iPhone 发一条测试推送")
    p = sub.add_parser("remind", help="建一条提醒")
    when = p.add_mutually_exclusive_group(required=True)
    when.add_argument("--at", help="--tz 的当地时刻，如 2026-12-10T09:00；写了偏移（…+08:00、…Z）就照偏移")
    when.add_argument("--in", dest="within", help="过多久：90s、10m、2h、1d")
    p.add_argument("--repeat", help="重复：daily、weekdays、weekly、monthly，或 30s、10m、2h、2d、1w")
    p.add_argument("--until", help="重复到什么时候为止，写法同 --at")
    p.add_argument("--tz", help="时区，默认这台 Mac 的")
    p.add_argument("-c", "--conversation", help="发在哪个对话；不给就发在“秘书”对话")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("beat", help="让入口马上跑一次心跳，打出结果")
    p.add_argument("--wait", type=float, default=300.0, help="最多等几秒，默认 300")
    p = sub.add_parser("consent", help="你本人、家里人的私事发不发云端：列出来，或者改一类")
    p.add_argument("topic", nargs="?", choices=list(consent.TOPICS), help="哪一类")
    p.add_argument("how", nargs="?", choices=list(SENDS), help="on 以后都发、off 不发、ask 每次先问")
    args = ap.parse_args(argv)
    if args.cmd == "consent" and args.topic and not args.how:
        ap.error("说清怎么改：on、off 或 ask")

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
        elif args.cmd == "reset-keys":
            keys = reset_keys(pool, s)
            print(f"换好了：网关钥匙 {keys.ohttp[0].id}，推送发件钥匙 {keys.push[0].id}。所有设备要重新配对"
                  "（local-helper secretary pair）")
        elif args.cmd == "push-test":
            return push_test(pool, s)
        elif args.cmd == "beat":
            return beat(pool, wait=args.wait)
        elif args.cmd == "consent":
            sends(pool, s, args.topic, args.how)
        elif args.cmd == "remind":
            r = remind(pool, s, " ".join(args.text), at=args.at, within=args.within, tz=args.tz,
                       conversation=args.conversation, repeat=args.repeat, until=args.until)
            due = datetime.fromtimestamp(r["due_ms"] / 1000, ZoneInfo(r["tz"]))
            print(f"建好了提醒 {r['reminder_id']}：{due:%Y-%m-%d %H:%M:%S}（{r['tz']}）{r['text']}"
                  + (f"；重复：{r['repeat']['text']}" if r["repeat"] else ""))
    except Conflict as e:
        print(f"操作未执行（{e.result.code}）", file=sys.stderr)
        return 1
    except auth.NoDevice as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        pool.close()
    return 0
