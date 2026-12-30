"""本机管理命令。新建令牌和改变授权只能由所有者在本机执行。"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from . import auth, authorization, erase
from .config import Settings
from .db import COLD, Quarantined, make_pool, migrate, quarantine
from .ingest import LEDGER_LOCK


def permission(args: argparse.Namespace, conn) -> int:
    if args.do != "list":
        if args.do == "allow" and args.activity not in ("collect", "retain", "access"):
            raise ValueError("只可授权采集、保留和回查")
        party = args.party or (authorization.HERE if args.activity in (authorization.COLLECT, authorization.RETAIN) else None)
        if party is None:
            raise ValueError(f"{args.activity} needs a party: a device_id or * for access")
        until = getattr(args, "until", None)
        if until and until.tzinfo is None:
            until = until.astimezone()
        with conn.transaction():
            if args.do == authorization.REVOKE and quarantine(conn) == COLD:       # 撤回一条拒绝，会让被它压着的允许重新生效
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
                if authorization.load(conn).decisions.get((args.source, args.activity, party), ("",))[0] == authorization.DENY:
                    raise ValueError("手工恢复还没核对完，不能撤回一条拒绝：什么都没改")
            authorization.decide(conn, args.source, args.activity, party, args.do, until)
        print(f"{args.do} {args.source} {args.activity} {party}" + (f" until {until.isoformat()}" if until else ""))
    else:
        rules = authorization.load(conn)
        for (source, activity, party), (effect, expires) in sorted(rules.decisions.items()):
            state = "expired" if expires is not None and expires <= rules.at else effect
            print(f"{source}\t{activity}\t{party}\t{state}" + (f"\t{expires.isoformat()}" if expires else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(sys.argv[1:] if argv is None else argv)
    except Quarantined as e:
        print(e, file=sys.stderr)
        return 1


def _run(argv: list[str]) -> int:
    if argv[:1] == ["secretary"]:                 # 自己的一套子命令和帮助：local-helper secretary -h
        from .secretary import cli as secretary_cli
        return secretary_cli.main(argv[1:])
    if argv[:1] == ["backup"]:                    # 受保护备份与校验：local-helper backup -h
        from . import backup as backup_cli
        return backup_cli.cli_main(argv[1:], volume_probe=backup_cli.host_volume_probe())
    if argv[:1] == ["rehearse"]:                  # 离线恢复演练：local-helper rehearse -h
        from . import backup, rehearsal
        return rehearsal.cli_main(argv[1:], volume_probe=backup.host_volume_probe())
    ap = argparse.ArgumentParser(prog="local-helper", description="个人数据记录系统")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("token")
    p.add_argument("--name", required=True)
    p.add_argument("--platform", required=True, choices=("macos", "windows"))
    p.add_argument("--scopes", default="write")
    p = sub.add_parser("permission", help="what each source may be used for (docs/authorization.md)")
    ps = p.add_subparsers(dest="do", required=True)
    ps.add_parser("list", help="show current decisions")
    for effect, what in ((authorization.ALLOW, "approve"), (authorization.DENY, "refuse, over any approval"), (authorization.REVOKE, "withdraw an approval or a refusal")):
        q = ps.add_parser(effect, help=what)
        q.add_argument("source", help="a source_id, or * for every source")
        q.add_argument("activity", choices=authorization.ACTIVITIES)
        q.add_argument("party", nargs="?", help="旧版 analyze/disclose 仅能停用。access: a device_id, or *. Not needed for collect and retain")
        if effect == authorization.ALLOW:
            q.add_argument("--until", type=datetime.fromisoformat, help="when the approval ends, e.g. 2027-01-31T18:00; local time without a zone")
    p = sub.add_parser("revoke")
    p.add_argument("device_id")
    sub.add_parser("secretary", help="配对收件入口：local-helper secretary -h")
    sub.add_parser("backup", help="受保护备份与校验：local-helper backup -h（须显式指定目的地）")
    sub.add_parser("rehearse", help="离线恢复演练：local-helper rehearse -h（须显式指定空目录和空库）")
    p = sub.add_parser("retention", help="what keeping the archive costs, and what a shorter retention would leave out. Changes nothing (docs/retention.md)")
    p.add_argument("--device", required=True, help="tell only what this device_id may read")
    p.add_argument("--source", help="only this source_id")
    p.add_argument("--kind", action="append", help="only this kind. Can be repeated")
    p.add_argument("--from", dest="t_from", help="event time, included, e.g. 2026-12-08T14:00; local time without a zone")
    p.add_argument("--to", dest="t_to", help="event time, excluded")
    p.add_argument("--keep-since", action="append", default=[], metavar="TIME", help="a scenario: what only older items use. Can be repeated")
    p = sub.add_parser("erase", help="彻底删除、只删图（docs/删除.md）；不加 --execute 只预演")
    es = p.add_subparsers(dest="what", required=True)
    q = es.add_parser("range", help="删一段时间（可以再限定来源、App）")
    q.add_argument("--from", dest="t_from", required=True, help="开始（含），如 2026-12-08T14:00；不写时区按本地时间")
    q.add_argument("--to", dest="t_to", required=True, help="结束（不含）")
    q.add_argument("--source", help="只删这个来源的，如 mac:manual")
    q.add_argument("--app", help="按应用标识筛选前台活动和历史屏幕记录")
    q = es.add_parser("conversation", help="删一个对话：屏幕上的（--app 和 --title），或秘书的（--id）")
    q.add_argument("--app")
    q.add_argument("--title", help="对话的标题（聊天窗口的标题）")
    q.add_argument("--id", help="秘书的对话编号：整个对话一起删，不能和别的条件一起给")
    q.add_argument("--from", dest="t_from")
    q.add_argument("--to", dest="t_to")
    es.add_parser("recover", help="查看上次删除未完成的本地文件工作，加 --execute 继续")
    es.add_parser("rules", help="只删图的规则（docs/删除规则.md）现在就跑一遍")
    q = es.add_parser("memory", help="清除一条历史记忆（关于我.md、我的习惯.md 行尾的编号，如 f12）")
    q.add_argument("id", help="编号，如 f12、h3")
    q = es.add_parser("errand", help="删办的一件事（历史记录）：他说的话、每一步、由它写出来的")
    q.add_argument("id", help="编号，如 2026-12-20-153012（App 里那件事的页面上有）")
    for name, q in es.choices.items():
        q.add_argument("--execute", action="store_true", help="真删（不加只预演，什么都不改）")
        if name not in ("rules", "recover"):
            q.add_argument("--turns", action="store_true", help="引用过被删内容的秘书问答也一并删")
    args = ap.parse_args(argv)
    if args.cmd == "erase" and args.what == "conversation" and not (args.id or (args.app and args.title)):
        ap.error("erase conversation：要么给 --id（秘书的对话），要么给 --app 和 --title（屏幕上的对话）")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = Settings.from_env()

    if args.cmd == "migrate":
        applied = migrate(s.dsn)
        print("已执行：" + (", ".join(f"{v:03d}" for v in applied) if applied else "无（已是最新）"))
        return 0

    # 手工恢复还没核对完的库上，只许这几个：看决定，和只会收紧的
    closing = args.cmd in ("erase", "revoke") or args.cmd == "permission" and args.do != authorization.ALLOW
    pool = make_pool(s.dsn, max_size=4, cold=True) if closing else make_pool(s.dsn, max_size=4)
    try:
        if args.cmd == "token":
            with pool.connection() as conn, conn.transaction():
                device_id = auth.create_device(conn, args.name, args.platform)
                token = auth.create_token(conn, device_id, args.scopes.split(","))
            print(f"设备编号：{device_id}\n令牌（只显示这一次）：{token}")
        elif args.cmd == "permission":
            with pool.connection() as conn:
                return permission(args, conn)
        elif args.cmd == "revoke":
            with pool.connection() as conn:
                print(auth.revoke_device(conn, args.device_id))
        elif args.cmd == "retention":
            from . import retention
            print(retention.cli(args, s, pool))
        elif args.cmd == "erase":
            rep = erase.cli(args, s, pool)
            print(erase.text(rep))
            return 1 if rep.get("errors") else 0
    except auth.NoDevice as e:
        print(e, file=sys.stderr)
        return 1
    except ValueError as e:
        if args.cmd not in ("permission", "token", "retention"):
            raise
        print(e, file=sys.stderr)
        return 1
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
