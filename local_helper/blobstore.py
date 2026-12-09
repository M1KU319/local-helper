"""文件存储。两种后端，接口相同：本地目录（fs）和兼容 S3 的对象存储（s3）。

所有文件都按内容指纹（SHA-256）命名，所以同一个文件只存一份，重传不会重复。
传上来的文件进文件库都走 known、keep（8090 的 PUT /v1/blobs/…，秘书入口的分块上传 secretary/uploads.py）。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import BinaryIO, Iterator, Protocol

from .config import Settings


def blob_key(sha256: str) -> str:
    return f"blobs/{sha256[:2]}/{sha256[2:4]}/{sha256}"


class HashMismatch(ValueError):
    def __init__(self, expected: str, actual: str):
        super().__init__(f"指纹对不上：说的是 {expected}，算出来是 {actual}")
        self.expected, self.actual = expected, actual


def known(conn, sha256: str) -> dict | None:
    """文件库里已经有这个文件（登记过）：{sha256, byte_size, mime}；没有是 None。"""
    return conn.execute("SELECT sha256, byte_size, mime FROM blobs WHERE sha256 = %s", (sha256,)).fetchone()


def keep(conn, store: "BlobStore", sha256: str, path: str, size: int, mime: str | None, actual: str) -> None:
    """传完的一个文件进文件库。path 是 store.tmp_dir() 里的临时文件，actual 是收的时候算出的指纹。
    指纹对不上：抛 HashMismatch（临时文件归调用方删）。先放进文件库再登记：顺序反了会出现“有记录、没文件”。
    彻底删过的文件（erased_blobs，erase.py）又传上来：照样放进来、登记；收件时那一批没有记录用它就扫掉（erase.sweep），
    一直没有批次用它的，一小时后扫掉（erase.sweep_stale）。"""
    from .ingest import register_blob     # ingest 引着这个模块

    if actual != sha256:
        raise HashMismatch(sha256, actual)
    store.put_file(blob_key(sha256), path)
    register_blob(conn, sha256, size, mime)


def batch_key(sha256: str, year: int, month: int, suffix: str) -> str:
    return f"inbox/{year:04d}/{month:02d}/{sha256}{suffix}"


class BlobStore(Protocol):
    def has(self, key: str) -> bool: ...
    def put_file(self, key: str, path: str) -> None: ...
    def put_bytes(self, key: str, data: bytes) -> None: ...
    def get_bytes(self, key: str) -> bytes: ...
    def iter_bytes(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]: ...
    def tmp_dir(self) -> str: ...
    def replace_bytes(self, key: str, data: bytes) -> None: ...   # 只给彻底删除用：改写封存的批次
    def delete(self, key: str) -> None: ...                       # 只给彻底删除用；已经没了不报错（中途断了重做）


class FSBlobStore:
    """本地目录后端。写入是“先写临时文件并落盘，再改名”，断电不会留下半个文件。"""

    def __init__(self, root: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "tmp").mkdir(exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / key

    def tmp_dir(self) -> str:
        return str(self.root / "tmp")

    def has(self, key: str) -> bool:
        return self._path(key).is_file()

    def _publish(self, tmp_path: str, key: str, replace: bool = False) -> None:
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and not replace:
            os.unlink(tmp_path)
            return
        with open(tmp_path, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp_path, dest)
        self._sync_dir(dest.parent)

    @staticmethod
    def _sync_dir(path: Path) -> None:
        dir_fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def put_file(self, key: str, path: str) -> None:
        if os.path.dirname(os.path.abspath(path)) != os.path.abspath(self.tmp_dir()):
            fd, tmp = tempfile.mkstemp(dir=self.tmp_dir())
            os.close(fd)
            shutil.copyfile(path, tmp)
            path = tmp
        self._publish(path, key)

    def put_bytes(self, key: str, data: bytes, replace: bool = False) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.tmp_dir())
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        self._publish(tmp, key, replace)

    def replace_bytes(self, key: str, data: bytes) -> None:
        """整个换掉（先写临时文件再改名，不会留下半个文件）。"""
        self.put_bytes(key, data, replace=True)

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()
            self._sync_dir(path.parent)

    def get_bytes(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def open(self, key: str) -> BinaryIO:
        return open(self._path(key), "rb")

    def iter_bytes(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        with self.open(key) as f:
            while chunk := f.read(chunk_size):
                yield chunk


class S3BlobStore:
    """S3 后端：SeaweedFS、Garage、AWS S3 等都可以。"""

    def __init__(self, bucket: str, endpoint: str | None, access_key: str | None,
                 secret_key: str | None, region: str = "us-east-1", client=None):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = client or boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5}),
        )
        self._tmp = tempfile.mkdtemp(prefix="local-helper-s3-")
        try:
            self.client.head_bucket(Bucket=bucket)
        except Exception:
            self.client.create_bucket(Bucket=bucket)

    def tmp_dir(self) -> str:
        return self._tmp

    def has(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def put_file(self, key: str, path: str) -> None:
        if not self.has(key):
            self.client.upload_file(path, self.bucket, key)
        if os.path.dirname(os.path.abspath(path)) == os.path.abspath(self._tmp):
            os.unlink(path)

    def put_bytes(self, key: str, data: bytes) -> None:
        if not self.has(key):
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data)

    def replace_bytes(self, key: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def get_bytes(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def iter_bytes(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]:
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        yield from body.iter_chunks(chunk_size)


def make_blobstore(s: Settings) -> BlobStore:
    if s.blob_backend == "fs":
        return FSBlobStore(s.blob_dir)
    if s.blob_backend == "s3":
        return S3BlobStore(s.s3_bucket, s.s3_endpoint, s.s3_access_key, s.s3_secret_key, s.s3_region)
    raise ValueError(f"未知的文件存储后端：{s.blob_backend}")
