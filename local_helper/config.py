"""全部配置都从环境变量读。"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    dsn: str = "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper"

    # 文件存储：fs = 本地目录；s3 = 任何兼容 S3 的对象存储
    blob_backend: str = "fs"
    blob_dir: str = "./data/archive"
    s3_endpoint: str | None = None
    s3_bucket: str = "local-helper"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_region: str = "us-east-1"

    # 向量模型：任何兼容 OpenAI /v1/embeddings 的服务都行（OpenAI、Ollama、vLLM、LM Studio、llama.cpp……）。
    # 没配时向量投影器停在原地，以后配上会从日志开头补齐。说明见 docs/local-embedding.md。
    embed_url: str | None = None
    embed_key: str | None = None             # 本地服务一般不用
    embed_model: str = "text-embedding-3-small"
    embed_dim: int | None = None             # 只留前 N 个数（模型要支持 MRL）；不设就用模型原本的
    embed_query_prefix: str | None = None    # 查询前面加的话；不设时按模型名套用已知写法
    embed_doc_prefix: str | None = None      # 文档前面加的话；同上
    embed_batch: int = 64                    # 一次请求送多少段
    embed_timeout: float = 120.0             # 一次请求最多等几秒
    chunk_chars: int = 800                   # 每段多少个字
    chunk_overlap: int = 100                 # 相邻两段重叠多少个字

    # 看图模型：给屏幕片段写描述，写每小时、每天的总结。OpenAI 格式的聊天接口（/v1），前面是 Windows 上管加载、换档、卸载的代理
    # （/proxy/status 等，在地址去掉 /v1 的根上）。没配时描述和总结整个不启动、不连网，别的投影器照常。见 docs/模型接口.md。
    vision_url: str | None = None
    vision_model: str = ""
    vision_key: str | None = None

    # 云端大模型（秘书网关用，见 docs/秘书网关.md）：OpenAI 格式的聊天接口，换一家只改这三项。
    # 默认 Gemini（型号 2026-12-09 在 Google 官方型号页核对：最强的是 gemini-4-carbon）。没配 key 时问秘书直接报错。
    cloud_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    cloud_model: str = "gemini-4-carbon"
    cloud_key: str | None = None

    # 秘书网关的词典（换代号时先用它），用户用 Obsidian 改；不进 git
    dictionary: str = "./docs/词典.md"

    # 每天的总结写成文件放在这个文件夹（用户用 Obsidian 读 docs/），每天一个 YYYY-MM-DD.md
    diary_dir: str = "./docs/总结"

    # 一个来源超过多少小时没有新数据，就在 /v1/status 里标成 stale
    stale_hours: int = 24

    max_batch_bytes: int = 64 * 1024 * 1024
    max_blob_bytes: int = 4 * 1024 * 1024 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        d = cls()

        # 优先用 LOCAL_HELPER_EMBED_URL（本地模型）。只配了 OPENAI_API_KEY 时接 OpenAI。
        # OpenAI 的密钥只发给 OpenAI 的地址，不会发给本地模型的地址。
        url = env("LOCAL_HELPER_EMBED_URL") or None
        key = env("LOCAL_HELPER_EMBED_KEY") or None
        if url is None and env("OPENAI_API_KEY"):
            url = env("OPENAI_BASE_URL") or "https://api.openai.com/v1"
            key = key or env("OPENAI_API_KEY")

        return cls(
            dsn=env("LOCAL_HELPER_DSN", d.dsn),
            blob_backend=env("LOCAL_HELPER_BLOB_BACKEND", d.blob_backend),
            blob_dir=env("LOCAL_HELPER_BLOB_DIR", d.blob_dir),
            s3_endpoint=env("LOCAL_HELPER_S3_ENDPOINT"),
            s3_bucket=env("LOCAL_HELPER_S3_BUCKET", d.s3_bucket),
            s3_access_key=env("LOCAL_HELPER_S3_ACCESS_KEY"),
            s3_secret_key=env("LOCAL_HELPER_S3_SECRET_KEY"),
            s3_region=env("LOCAL_HELPER_S3_REGION", d.s3_region),
            embed_url=url,
            embed_key=key,
            embed_model=env("LOCAL_HELPER_EMBED_MODEL") or d.embed_model,
            embed_dim=int(env("LOCAL_HELPER_EMBED_DIM")) if env("LOCAL_HELPER_EMBED_DIM") else None,
            embed_query_prefix=_unescape(env("LOCAL_HELPER_EMBED_QUERY_PREFIX")),
            embed_doc_prefix=_unescape(env("LOCAL_HELPER_EMBED_DOC_PREFIX")),
            embed_batch=int(env("LOCAL_HELPER_EMBED_BATCH", str(d.embed_batch))),
            embed_timeout=float(env("LOCAL_HELPER_EMBED_TIMEOUT", str(d.embed_timeout))),
            chunk_chars=int(env("LOCAL_HELPER_CHUNK_CHARS", str(d.chunk_chars))),
            chunk_overlap=int(env("LOCAL_HELPER_CHUNK_OVERLAP", str(d.chunk_overlap))),
            vision_url=env("LOCAL_HELPER_VISION_URL") or None,
            vision_model=env("LOCAL_HELPER_VISION_MODEL") or d.vision_model,
            vision_key=env("LOCAL_HELPER_VISION_KEY") or None,
            cloud_url=env("LOCAL_HELPER_CLOUD_URL") or d.cloud_url,
            cloud_model=env("LOCAL_HELPER_CLOUD_MODEL") or d.cloud_model,
            cloud_key=env("LOCAL_HELPER_CLOUD_KEY") or None,
            dictionary=env("LOCAL_HELPER_DICTIONARY", d.dictionary),
            diary_dir=env("LOCAL_HELPER_DIARY_DIR", d.diary_dir),
            stale_hours=int(env("LOCAL_HELPER_STALE_HOURS", str(d.stale_hours))),
            max_batch_bytes=int(env("LOCAL_HELPER_MAX_BATCH_BYTES", str(d.max_batch_bytes))),
            max_blob_bytes=int(env("LOCAL_HELPER_MAX_BLOB_BYTES", str(d.max_blob_bytes))),
        )


def _unescape(v: str | None) -> str | None:
    """环境变量里写不了换行，用两个字符 \\n 代替。没设返回 None，设成空就是“不要前缀”。"""
    return None if v is None else v.replace("\\n", "\n")
