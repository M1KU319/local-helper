"""入口自己的钥匙（docs/秘书接口.md 第 2.3、2.4 节）：网关钥匙（解请求）、推送发件钥匙（加密推送）。

放在 data/secretary/（LOCAL_HELPER_SECRETARY_DIR），目录 700、每把一个 PEM 文件 600；每次用到目录都查一下（tmutil isexcluded），
不进 Time Machine。文件名带编号和生成时刻：ohttp-<key_id>-<YYYYMMDDTHHMMSSZ>.pem、push-<k>-<…>.pem。
这个目录里别的文件（APNs 的 .p8）不管。

  · 没有钥匙就生成：网关钥匙 key_id = 1，推送发件钥匙 k = 1。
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
KINDS = ("ohttp", "push")
_NAME = re.compile(r"^(ohttp|push)-([0-9]{1,3})-([0-9]{8}T[0-9]{6}Z)\.pem$")
log = logging.getLogger("local_helper.secretary")


@dataclass(frozen=True)
class Key:
    kind: str                       # ohttp：网关钥匙；push：推送发件钥匙
    id: int                         # key_id 或 k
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
        self.push: list[Key] = []
        self.load()

    def load(self) -> None:
        found: dict[str, list[Key]] = {k: [] for k in KINDS}
        if self.root.is_dir():
            for p in self.root.iterdir():
                m = _NAME.match(p.name)
                if m:
                    created = datetime.strptime(m[3], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                    sk = load_pem_private_key(p.read_bytes(), password=None)
                    found[m[1]].append(Key(m[1], int(m[2]), created, sk, p))  # type: ignore[arg-type]
        for k in KINDS:
            found[k].sort(key=lambda x: x.created, reverse=True)
        self.ohttp, self.push = found["ohttp"], found["push"]

    # ───────────── 给入口和配对用 ─────────────

    def gateway(self, key_id: int) -> Key | None:
        return next((k for k in self.ohttp if k.id == key_id), None)

    def ohttp_keys(self) -> bytes:
        """二维码和 hello 里的 ohttp_keys：所有在用的网关公钥，最新的在最前。"""
        return wire.ohttp_keys([wire.key_config(k.id, k.pub) for k in self.ohttp])

    def push_keys(self) -> list[dict]:
        return [{"k": k.id, "pub": wire.b64(k.pub)} for k in self.push]

    def push_key(self, k: int | None) -> Key:
        """这台设备记着的那把；已删就用最新的（通知扩展解不开时显示占位字，下次 hello 后恢复）。"""
        return next((x for x in self.push if x.id == k), self.push[0])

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

    def _new(self, kind: str, key_id: int, now: datetime) -> None:
        """写完、落盘，才改成正式的名字，目录也落盘。断电留下半把钥匙的话，load() 读不了它，入口再也起不来。"""
        sk = ec.generate_private_key(ec.SECP256R1())
        path = self.root / f"{kind}-{key_id}-{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.pem"
        tmp = self.root / f"{kind}.tmp"            # 名字固定：上次断在半路剩下的，这次盖掉
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(sk.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self._sync()
        log.info("生成了新钥匙：%s %d", kind, key_id)

    def rotate(self, now: datetime | None = None) -> bool:
        """没有就生成；最新的超过 30 天就换；超过 60 天的删。有变化返回 True。"""
        now = now or datetime.now(timezone.utc)
        self._dir()
        changed = False
        for kind in KINDS:
            have: list[Key] = getattr(self, kind)
            if not have or now - have[0].created > ROTATE:
                self._new(kind, have[0].id % 255 + 1 if have else 1, now)
                changed = True
            for k in have:
                if now - k.created > DELETE:
                    k.path.unlink()
                    log.info("删掉了过期的钥匙：%s %d", kind, k.id)
                    changed = True
        if changed:
            self.load()
        return changed

    def reset(self, now: datetime | None = None) -> None:
        """怀疑私钥泄露：生成新的，删掉以前的全部。所有设备要重新配对。先写新的再删：断在中间，编号也接得下去。"""
        now = now or datetime.now(timezone.utc)
        self._dir()
        for kind in KINDS:
            have: list[Key] = getattr(self, kind)
            last = max((k.id for k in have), default=0)
            self._new(kind, last % 255 + 1, now)
            for k in have:
                k.path.unlink()
            self._sync()
        self.load()
