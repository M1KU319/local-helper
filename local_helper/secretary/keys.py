"""入口自己的钥匙（docs/protocol.md，历史章节编号见该页的旧协议链接）：网关钥匙，解 App 发来的请求。

放在 data/secretary/（LOCAL_HELPER_SECRETARY_DIR），目录 700、每把一个 PEM 文件 600；每次用到目录都查一下（tmutil isexcluded），
不进 Time Machine。文件名带编号和生成时刻：ohttp-<key_id>-<YYYYMMDDTHHMMSSZ>.pem。
这个目录里别的文件（包括以前推送用的钥匙）不读、不改、不删。

  · 没有钥匙就生成：key_id = 1。
  · rotate()：入口启动时查一次，之后每天查一次。最新的超过 30 天就生成一把新的（编号加一，1–255 循环）；超过 60 天的删掉私钥文件。
  · reset()：生成新的、删掉以前的全部（编号接着往后数，旧设备拿旧编号来时收到 400 #ohttp-key，提示重新配对）。
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (Encoding, NoEncryption, PrivateFormat,
                                                          load_pem_private_key)

from . import wire

ROTATE, DELETE = timedelta(days=30), timedelta(days=60)
_NAME = re.compile(r"ohttp-([0-9]{1,3})-([0-9]{8}T[0-9]{6}Z)\.pem")
log = logging.getLogger("local_helper.secretary")


@dataclass(frozen=True)
class Key:
    id: int                         # key_id
    created: datetime
    sk: ec.EllipticCurvePrivateKey
    path: Path

    @property
    def pub(self) -> bytes:
        return wire.p256_public(self.sk)


class Keys:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.ohttp: list[Key] = []      # 最新的在最前
        self.load()

    def load(self) -> None:
        ohttp: list[Key] = []
        if self.root.is_dir():
            for p in self.root.iterdir():
                if m := _NAME.fullmatch(p.name):
                    created = datetime.strptime(m[2], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                    ohttp.append(Key(int(m[1]), created, load_pem_private_key(p.read_bytes(), password=None), p))  # type: ignore[arg-type]
        self.ohttp = sorted(ohttp, key=lambda k: k.created, reverse=True)

    # ───────────── 给入口和配对用 ─────────────

    def gateway(self, key_id: int) -> Key | None:
        return next((k for k in self.ohttp if k.id == key_id), None)

    def ohttp_keys(self) -> bytes:
        """二维码和 hello 里的 ohttp_keys：所有在用的网关公钥，最新的在最前。"""
        return wire.ohttp_keys([wire.key_config(k.id, k.pub) for k in self.ohttp])

    # ───────────── 生成、换、删 ─────────────

    def _dir(self) -> None:
        """目录 700；不进 Time Machine：每次（入口启动、每天换钥匙时）都查一下，没排除就排除（目录可能是别人先建好的）。"""
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(self.root, 0o700)
        out = subprocess.run(["tmutil", "isexcluded", str(self.root)], check=True, capture_output=True, text=True).stdout
        if not out.startswith("[Excluded]"):
            subprocess.run(["tmutil", "addexclusion", str(self.root)], check=True, capture_output=True)

    def _sync(self) -> None:
        fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _new(self, key_id: int, now: datetime) -> None:
        """写完、落盘，才改成正式的名字，目录也落盘。断电留下半把钥匙的话，load() 读不了它，入口再也起不来。"""
        sk = ec.generate_private_key(ec.SECP256R1())
        path = self.root / f"ohttp-{key_id}-{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.pem"
        tmp = self.root / "ohttp.tmp"              # 名字固定：上次断在半路剩下的，这次盖掉
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(sk.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self._sync()
        log.info("生成了新的网关钥匙：%d", key_id)

    def rotate(self, now: datetime | None = None) -> bool:
        """没有就生成；最新的超过 30 天就换；超过 60 天的删。有变化返回 True。"""
        now = now or datetime.now(timezone.utc)
        self._dir()
        old = [k.path for k in self.ohttp if now - k.created > DELETE]
        renew = not self.ohttp or now - self.ohttp[0].created > ROTATE
        if renew:
            self._new(self.ohttp[0].id % 255 + 1 if self.ohttp else 1, now)
        for p in old:
            p.unlink()
            log.info("删掉了过期的钥匙：%s", p.name)
        if renew or old:
            self.load()
        return bool(renew or old)

    def reset(self, now: datetime | None = None) -> None:
        """怀疑私钥泄露：生成新的，删掉以前的全部。所有设备要重新配对。先写新的再删：断在中间，编号也接得下去。"""
        now = now or datetime.now(timezone.utc)
        self._dir()
        old = [k.path for k in self.ohttp]
        self._new(max((k.id for k in self.ohttp), default=0) % 255 + 1, now)
        for p in old:
            p.unlink()
        self._sync()
        self.load()
