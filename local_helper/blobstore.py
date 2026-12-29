"""文件库：本机的一个目录（LOCAL_HELPER_BLOB_DIR）。blobs/ 是文件，inbox/ 是封存的批次，tmp/ 是还没放进来的。

所有文件都按内容指纹（SHA-256）命名，所以同一个文件只存一份，重传不会重复。
传上来的文件进文件库都走 present、keep（8090 的 PUT /v1/blobs/…，秘书入口的分块上传 secretary/uploads.py）。
“有没有这个文件”只问 present：登记着、文件也在、大小对得上才算有。登记着、文件没了的，再传一遍就补上；
常驻的投影器每天核对一次少了几个（erase.check_files）。
“放进来并登记”（keep）和“查没有记录在用、再删”（erase.finish_files）拿同一把锁：收件的锁（ingest.LEDGER_LOCK）。
登记着、一直没有记录用的，erase.sweep_unused 删；放进来了、没登记成的，照 tmp/ 里留着的那一个删（erase._clean_tmp）。从不扫 blobs/ 找没登记的。
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Iterable, Iterator


def blob_key(sha256: str) -> str:
    return f"blobs/{sha256[:2]}/{sha256[2:4]}/{sha256}"


class Offline(OSError):
    """整个文件库读不了（盘没挂上、目录挪走了），不是少了哪一个文件：什么都不能当成“没有”。"""


class NotAFile(ValueError):
    """那个位置上的不是放在这个库里的普通文件：是链接、文件夹，或者上面哪一级目录通到库外面去了。"""


class HashMismatch(ValueError):
    def __init__(self, expected: str, actual: str):
        super().__init__(f"指纹对不上：说的是 {expected}，算出来是 {actual}")
        self.expected, self.actual = expected, actual


def present(conn, store: "BlobStore", shas: Iterable[str]) -> dict[str, dict]:
    """这些文件里文件库有的：登记着，文件也在，大小和登记的一样。返回 {指纹: {sha256, byte_size, mime}}，没有的不在里面。
    刚编出来、还等着放进去的 MP4（erase_files）也算没有。"""
    rows = conn.execute("SELECT sha256, byte_size, mime FROM blobs WHERE sha256 = ANY(%s)", (list(shas),)).fetchall()
    return {r["sha256"]: r for r in rows if store.size(blob_key(r["sha256"])) == r["byte_size"]}


def keep(conn, store: "BlobStore", sha256: str, path: str, size: int, mime: str | None, actual: str, source: str) -> None:
    """传完的一个文件进文件库。path 是 store.tmp_dir() 里的临时文件，actual 是收的时候算出的指纹；指纹对不上：抛 HashMismatch。
    先放进文件库再登记：顺序反了会出现“有记录、没文件”。临时文件留着（硬链接，不多占地方），调用方在事务提交以后删：
    没登记成（出错、断电）的，后台活照留下的它认出来，连放进去的那一份一起删（erase._clean_tmp）。
    登记着、文件没了的（present 说没有）：放回去，登记那一行照这一次的大小、时刻写（ingest.register_blob）。
    落盘慢，在拿锁以前做；锁里只改名、登记：清理的那一头（erase.finish_files）也拿这把锁，看到的要么是放进来以前，要么是登记以后。
    彻底删过的文件（erased_blobs，erase.py）又传上来：照样放进来、登记；收件时那一批没有记录用它就扫掉（erase.sweep）。
    source：它是哪个来源的。不许采集或保留的抛 authorization.NotAuthorized，在锁里看：传到一半时改了主意的也不留。"""
    from . import authorization
    from .ingest import LEDGER_LOCK, register_blob     # ingest 引着这个模块

    if actual != sha256:
        raise HashMismatch(sha256, actual)
    sync(path)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        if refusals := authorization.load(conn).storing([source]):
            raise authorization.NotAuthorized(refusals)
        store.link_file(blob_key(sha256), path)
        register_blob(conn, sha256, size, mime)


def batch_key(sha256: str, year: int, month: int, suffix: str) -> str:
    return f"inbox/{year:04d}/{month:02d}/{sha256}{suffix}"


def sync(path: str | Path) -> None:
    """一个文件（或目录：里面的改名、删除）落盘。"""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class BlobStore:
    """写入是“先写临时文件并落盘，再改名”，断电不会留下半个文件。
    目录要先建好（docs/mac.md）。不在就报错，不建一个空的：路径写错了、盘没挂上时，空的文件库会让收件写到别处、让删除以为没东西可删。
    create=False：只看的用，什么都不建，没有 tmp/ 也算文件库读不了。"""

    def __init__(self, root: str, *, create: bool = True):
        self.root = Path(root)
        if not self.root.is_dir():
            raise FileNotFoundError(f"没有文件库这个目录：{root}（LOCAL_HELPER_BLOB_DIR）")
        if create:
            (self.root / "tmp").mkdir(exist_ok=True)
        else:
            self._only_this()

    def _only_this(self) -> None:
        """要的那个文件不在：少的只是它一个（tmp/ 还在，它是建好文件库时就有的）；不是就抛 Offline。"""
        if not (self.root / "tmp").is_dir():
            raise Offline(f"文件库读不了：{self.root}")

    def tmp_dir(self) -> str:
        return str(self.root / "tmp")

    def has(self, key: str) -> bool:
        return self.size(key) is not None

    def size(self, key: str) -> int | None:
        """这个文件多少字节；没有是 None。整个文件库读不了、没有权限：抛错，不说没有。"""
        try:
            return (self.root / key).stat().st_size
        except FileNotFoundError:
            self._only_this()
            return None

    def stat(self, key: str) -> os.stat_result | None:
        """同上，但是不跟着链接走，只认放在这个库里的普通文件，别的抛 NotAFile（备份、retention.py）。只看名字、类型、大小，不读内容。"""
        path = self.root / key
        if not Path(os.path.realpath(path)).is_relative_to(os.path.realpath(self.root)):
            raise NotAFile(key)
        try:
            found = path.lstat()
        except FileNotFoundError:
            self._only_this()
            return None
        if not stat.S_ISREG(found.st_mode):
            raise NotAFile(key)
        return found

    def put_file(self, key: str, path: str) -> None:
        """把 tmp/ 里写好、落了盘的一个文件放进来（只改名）。"""
        self._place(key, path)

    def link_file(self, key: str, path: str) -> None:
        """同上，tmp/ 里的那一个留着：两个名字是同一个文件。那个位置上已经有一份的（没登记成的）换掉。"""
        twin = path + ".in"
        Path(twin).unlink(missing_ok=True)       # 上次断在这里留下的
        os.link(path, twin)
        self._place(key, twin)

    def _place(self, key: str, path: str) -> None:
        dest = self.root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, dest)
        sync(dest.parent)

    def put_bytes(self, key: str, data: bytes) -> None:
        """写一个文件；已经有这个 key 就整个换掉。"""
        fd, tmp = tempfile.mkstemp(dir=self.tmp_dir())
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        self._place(key, tmp)

    def delete(self, key: str) -> None:
        """只给彻底删除、清没提交的批次用；已经没了不报错（中途断了重做）。"""
        path = self.root / key
        try:
            path.unlink()
        except FileNotFoundError:
            self._only_this()
        else:
            sync(path.parent)

    def get_bytes(self, key: str) -> bytes:
        """没有这个文件：FileNotFoundError。整个文件库读不了：Offline。"""
        try:
            return (self.root / key).read_bytes()
        except FileNotFoundError:
            self._only_this()
            raise

    def read_range(self, key: str, offset: int, size: int) -> bytes:
        with open(self.root / key, "rb") as f:
            f.seek(offset)
            return f.read(size)

    def iter_bytes(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        with open(self.root / key, "rb") as f:
            while chunk := f.read(chunk_size):
                yield chunk
