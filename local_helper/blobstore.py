"""文件存储。两种后端，接口相同：本地目录（fs）和兼容 S3 的对象存储（s3）。

所有文件都按内容指纹（SHA-256）命名，所以同一个文件只存一份，重传不会重复。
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


def batch_key(sha256: str, year: int, month: int, suffix: str) -> str:
    return f"inbox/{year:04d}/{month:02d}/{sha256}{suffix}"


class BlobStore(Protocol):
    def has(self, key: str) -> bool: ...
    def put_file(self, key: str, path: str) -> None: ...
    def put_bytes(self, key: str, data: bytes) -> None: ...
    def get_bytes(self, key: str) -> bytes: ...
    def iter_bytes(self, key: str, chunk_size: int = 1 << 20) -> Iterator[bytes]: ...
    def tmp_dir(self) -> str: ...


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

    def _publish(self, tmp_path: str, key: str) -> None:
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            os.unlink(tmp_path)
            return
        with open(tmp_path, "rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp_path, dest)
        dir_fd = os.open(dest.parent, os.O_RDONLY)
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

    def put_bytes(self, key: str, data: bytes) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.tmp_dir())
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        self._publish(tmp, key)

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
