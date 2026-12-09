"""命令行。

  local-helper migrate                      建表 / 升级表结构
  local-helper pair-code [--scopes write]   生成一次性配对码（给 iPhone App 用）
  local-helper token --name 名字 --scopes read   直接发一个令牌（给服务器上的采集器、秘书用）
  local-helper project [--watch]            运行投影器（--watch 常驻；看图描述这类后台活只在常驻时跑）
  local-helper replay 名字                  让某个投影器清空并从头重放
  local-helper status                       每个来源新到什么时候、各存储追到哪儿了
  local-helper embed-check                  试一下配好的向量模型：通不通、几维、准不准、多快
  local-helper revoke 设备编号              作废一台设备的全部令牌
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import auth, embedcheck, query
from .blobstore import make_blobstore
from .config import Settings
from .db import make_pool, migrate
from .embedder import make_embedder
from .projections import Ctx, request_replay, run_all, watch
from .projections.registry import REGISTRY
from .vision import make_vision


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="local-helper", description="个人数据记录系统")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("pair-code")
    p.add_argument("--scopes", default="write")
    p.add_argument("--ttl", type=int, default=15, help="有效分钟数")
    p = sub.add_parser("token")
    p.add_argument("--name", required=True)
    p.add_argument("--platform", default="server")
    p.add_argument("--scopes", default="write")
    p = sub.add_parser("project")
    p.add_argument("--watch", action="store_true")
    p = sub.add_parser("replay")
    p.add_argument("name", choices=[x.name for x in REGISTRY])
    sub.add_parser("status")
    p = sub.add_parser("embed-check")
    p.add_argument("--samples", type=int, default=64, help="测速度用多少段文字")
    p = sub.add_parser("revoke")
    p.add_argument("device_id")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 不然每次调用向量模型都记一行
    s = Settings.from_env()

    if args.cmd == "migrate":
        applied = migrate(s.dsn)
        print("已执行：" + (", ".join(f"{v:03d}" for v in applied) if applied else "无（已是最新）"))
        return 0

    if args.cmd == "embed-check":
        emb = make_embedder(s)
        if emb is None:
            print("还没配向量模型：设 LOCAL_HELPER_EMBED_URL（本地模型）或 OPENAI_API_KEY，见 docs/local-embedding.md")
            return 1
        return embedcheck.run(emb, samples=args.samples, total_chars=embedcheck.text_in_store(s.dsn))

    pool = make_pool(s.dsn, max_size=4)
    try:
        if args.cmd == "pair-code":
            with pool.connection() as conn:
                code, expires = auth.create_pair_code(conn, args.scopes.split(","), args.ttl)
            print(f"配对码：{code}\n有效期至：{expires.isoformat()}")
        elif args.cmd == "token":
            with pool.connection() as conn, conn.transaction():
                device_id = auth.create_device(conn, args.name, args.platform)
                token = auth.create_token(conn, device_id, args.scopes.split(","))
            print(f"设备编号：{device_id}\n令牌（只显示这一次）：{token}")
        elif args.cmd == "project":
            ctx = Ctx(blobs=make_blobstore(s), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir))
            if args.watch:
                watch(pool, ctx, s.dsn)
            else:
                print(json.dumps(run_all(pool, ctx), ensure_ascii=False))
        elif args.cmd == "replay":
            with pool.connection() as conn:
                request_replay(conn, args.name)
            print(f"{args.name} 将在投影器下次运行时清空并从头重放")
        elif args.cmd == "status":
            ctx = Ctx(blobs=make_blobstore(s), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir))
            with pool.connection() as conn:
                out = query.status(conn, s.stale_hours, REGISTRY, ctx)
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        elif args.cmd == "revoke":
            with pool.connection() as conn:
                auth.revoke_device(conn, args.device_id)
            print("已作废")
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
