"""测“两件事同时做”的几样工具：停在两步之间（Gate），等对方做完或者卡在锁上（settled），扫遍哪儿还留着这些字（everywhere）。
不靠 sleep 碰运气：一头停在两步之间，另一头要么做完、要么确实在等锁，才往下走。"""

from __future__ import annotations

import gzip
import json
import threading
import time
from pathlib import Path

import zstandard

from local_helper import ingest


class Gate:
    """停在两步之间：走到这里的线程记下“到了”，等放行。只停第一次。"""

    def __init__(self):
        self.at, self.go, self.used = threading.Event(), threading.Event(), False

    def __call__(self) -> None:
        if self.used:
            return
        self.used = True
        self.at.set()
        assert self.go.wait(30), "没人放行"

    def reached(self) -> None:
        assert self.at.wait(30), "没走到要停的地方"


class Job(threading.Thread):
    """另一个线程里做一件事；join 时把它出的错抛出来，返回它的结果。"""

    def __init__(self, work, *args, **kw):
        super().__init__(daemon=True)
        self.work, self.error, self.result = lambda: work(*args, **kw), None, None
        self.start()

    def run(self) -> None:
        try:
            self.result = self.work()
        except BaseException as e:  # noqa: BLE001
            self.error = e

    def done(self):
        self.join(60)
        assert not self.is_alive(), "没做完"
        if self.error:
            raise self.error
        return self.result


def stop(monkeypatch, owner, name: str, *, after: bool = False, when=lambda *a, **kw: True) -> Gate:
    """owner.name 第一次被调（when 对得上的）时停住：调之前，或者调完、还没返回（after）。"""
    gate, real = Gate(), getattr(owner, name)

    def wrapped(*a, **kw):
        if not when(*a, **kw):
            return real(*a, **kw)
        if not after:
            gate()
        out = real(*a, **kw)
        if after:
            gate()
        return out
    monkeypatch.setattr(owner, name, wrapped)
    return gate


def settled(env, job: Job) -> bool:
    """等到 job 做完了，或者这个库里有连接在等锁（它被挡住了）。返回它做完了没有。"""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not job.is_alive():
            return True
        if env.scalar("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"):
            return False
        time.sleep(0.01)
    raise AssertionError("既没做完，也没在等锁")


def shorter(v, n: int):
    """每段字最多留 n 个（搬运器的 shorter）。"""
    if isinstance(v, str):
        return v[:n]
    if isinstance(v, dict):
        return {k: shorter(x, n) for k, x in v.items()}
    return [shorter(x, n) for x in v] if isinstance(v, list) else v


def cut_short(env, kind: str, ext_id: str, t_ms: int, payload: dict, n: int = 6, blobs: list = ()) -> dict:
    """一条 payload 放不下的屏幕记录，照搬运器的样子：全文压缩了存成一个文件（role 是 payload），记录里每段字只剩 n 个。"""
    data = zstandard.ZstdCompressor(level=6).compress(json.dumps(payload, ensure_ascii=False).encode())
    return {"source": "mac:screen", "kind": kind, "ext_id": ext_id, "t_event_ms": t_ms, "payload": {**shorter(payload, n), "cut": True},
            "blobs": [*blobs, {"sha256": env.w.put_blob(data, "application/zstd"), "role": "payload", "mime": "application/zstd", "name": "payload.json.zst"}]}


def _text(v: object) -> str:
    if isinstance(v, (bytes, memoryview)):
        return bytes(v).decode("utf-8", "replace")
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)


def unpacked(path: Path) -> bytes:
    data = path.read_bytes()
    if data[:4] == ingest.ZSTD_MAGIC:
        return zstandard.ZstdDecompressor().decompressobj().decompress(data)
    return gzip.decompress(data) if data[:2] == ingest.GZIP_MAGIC else data


def everywhere(env, words, *folders: Path) -> dict[str, int]:
    """这些字（不分大小写）还在哪儿：这个库里每张表的每一列（以后加的表自动扫到），这些文件夹里每个文件的名字和字节（压缩的解开）。
    钥匙（.pem）不看：里面是随机的字母，三个字母的词会碰巧撞上。返回 {表.列 或文件: 几处}；哪儿都没有是空的。"""
    words = [w.lower() for w in words]
    holds = lambda s: any(w in s.lower() for w in words)     # noqa: E731
    out: dict[str, int] = {}
    with env.pool.connection() as conn:
        tables = [r["t"] for r in conn.execute(
            "SELECT c.oid::regclass::text AS t FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname = 'public' ORDER BY 1")]
        assert {"records", "search_docs", "chunks", "erase_files"} <= set(tables)
        for t in tables:
            for row in conn.execute(f"SELECT * FROM {t}"):        # 表名来自系统目录
                for col, v in row.items():
                    if v is not None and holds(_text(v)):
                        out[f"{t}.{col}"] = out.get(f"{t}.{col}", 0) + 1
    for folder in folders:
        for p in folder.rglob("*"):
            if p.is_file() and p.suffix != ".pem" and (holds(p.name) or holds(_text(unpacked(p)))):
                out[str(p.relative_to(folder))] = 1
    return out
