"""Explicit data paths. Historic hand-written files stay addressable for backup and erasure."""
from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def _is_checkout(folder: Path) -> bool:
    """这个目录自己是不是 Local Helper 的项目目录，不往上找。它的 pyproject.toml 读不懂就报错，不能因此悄悄换一个存数据的地方。"""
    project = folder / "pyproject.toml"
    return ((folder / "local_helper/config.py").is_file() and project.is_file()
            and tomllib.loads(project.read_text(encoding="utf-8")).get("project", {}).get("name") == "local-helper")


PACKAGE_ROOT = Path(__file__).resolve().parent.parent      # 源码的项目目录，或者 wheel 装进去的 site-packages
FROM_SOURCE = _is_checkout(PACKAGE_ROOT)
# 相对路径、home() 和备份的重叠检查都以它为准。装好的 wheel 只认启动时所在的项目目录，在别处启动就用本人的固定目录，
# 不用 site-packages，也不用碰巧所在的目录。见 docs/mac.md「相对路径从哪里算」。
ROOT = (PACKAGE_ROOT if FROM_SOURCE else Path.cwd() if _is_checkout(Path()) else
        Path.home() / "Library/Application Support/local-helper")
PATHS: dict[str, tuple[str, str | None]] = {
    "LOCAL_HELPER_BLOB_DIR": ("blob_dir", "data/archive"),
    "LOCAL_HELPER_DICTIONARY": ("dictionary", "docs/词典.md"),
    "LOCAL_HELPER_DIARY_DIR": ("diary_dir", "docs/总结"),
    "LOCAL_HELPER_SECRETARY_DIR": ("secretary_dir", "data/secretary"),
    "LOCAL_HELPER_ERRAND_DIR": ("errand_dir", "data/errand"),
    "LOCAL_HELPER_PAIR_SOCKET": ("pair_socket", str(Path.home() / "Library/Application Support/bid.smarttally.secretary/pair.sock")),
    "LOCAL_HELPER_APNS_KEY_FILE_SANDBOX": ("apns_key_file_sandbox", None),
    "LOCAL_HELPER_APNS_KEY_FILE_PRODUCTION": ("apns_key_file_production", None),
    "LOCAL_HELPER_CHECKLIST": ("checklist", "docs/检查清单.md"),
    "LOCAL_HELPER_ABOUT_ME": ("about_me", "docs/关于我.md"),
    "LOCAL_HELPER_HABITS": ("habits", "docs/我的习惯.md"),
    "LOCAL_HELPER_ERASE_RULES": ("erase_rules", "docs/删除规则.md"),
}


def home() -> Path:
    """找主目录的 .env，测试库保护需要核对正式库名。git worktree的主目录是它从哪儿来的那一个；别的就是项目目录自己。"""
    git = ROOT / ".git"
    return (ROOT / git.read_text().split(":", 1)[1].strip()).resolve().parents[2] if git.is_file() else ROOT


@dataclass(frozen=True)
class Settings:
    dsn: str = "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper"
    blob_dir: str | None = None
    secretary_dir: str | None = None
    secretary_url: str | None = None
    secretary_local_url: str = "http://127.0.0.1:8091/lh"
    pair_socket: str | None = None
    max_batch_bytes: int = 64 * 1024 * 1024
    stale_hours: int = 24

    # Path references for earlier versions. Never launch their former services.
    dictionary: str | None = None
    diary_dir: str | None = None
    errand_dir: str | None = None
    checklist: str | None = None
    about_me: str | None = None
    habits: str | None = None
    erase_rules: str | None = None
    apns_key_file_sandbox: str | None = None
    apns_key_file_production: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str | None] = os.environ) -> "Settings":
        defaults = cls()
        return cls(
            **{f: v and str(ROOT / v) for name, (f, default) in PATHS.items() for v in [env.get(name) or default]},
            dsn=env.get("LOCAL_HELPER_DSN") or defaults.dsn,
            secretary_url=env.get("LOCAL_HELPER_SECRETARY_URL") or None,
            secretary_local_url=env.get("LOCAL_HELPER_SECRETARY_LOCAL_URL") or defaults.secretary_local_url,
            max_batch_bytes=int(env.get("LOCAL_HELPER_MAX_BATCH_BYTES") or defaults.max_batch_bytes),
            stale_hours=int(env.get("LOCAL_HELPER_STALE_HOURS") or defaults.stale_hours),
        )
