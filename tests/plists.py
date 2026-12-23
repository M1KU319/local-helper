"""launchd/ 里常驻任务的启动参数：测试照正式跑的那样起，不另写一份。"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

import uvicorn
from uvicorn.main import main as uvicorn_cli

ROOT = Path(__file__).resolve().parent.parent


def argv(name: str) -> list[str]:
    """这个任务真正跑的命令（读 .env 的那一截不要：测试自己给环境变量）。"""
    args = plistlib.loads((ROOT / "launchd" / f"local-helper.{name}.plist").read_bytes())["ProgramArguments"]
    return [a.replace("@REPO@/.venv/bin", str(Path(sys.executable).parent)) for a in args[args.index("--") + 1:]]


def config(name: str, app, **over) -> uvicorn.Config:
    """同样的参数在这个进程里起 uvicorn（app 是测试自己造的）；over：测试要换的，例如端口。"""
    args = argv(name)
    params = uvicorn_cli.make_context("uvicorn", args[args.index("uvicorn") + 1:]).params
    keep = ("host", "port", "lifespan", "access_log", "server_header", "limit_concurrency")
    return uvicorn.Config(app, **{**{k: params[k] for k in keep}, **over})
