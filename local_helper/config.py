"""全部配置都从环境变量读。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent      # 项目目录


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

    # 向量模型：本机的 OpenAI 格式 /v1/embeddings 服务（Ollama、vLLM、LM Studio、llama.cpp……），只认 LOCAL_HELPER_EMBED_URL。
    # 没配就直接报错（不会退到 OpenAI：要算向量的文字是原文）。说明见 docs/local-embedding.md。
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

    # 看图模型：给屏幕片段写描述，写每小时、每天的总结。OpenAI 格式的聊天接口（/v1），Windows 上的 Basalt；
    # 看状态、加载也在 /v1 下（/v1/status、/v1/load）。没配时描述和总结整个不启动、不连网，别的投影器照常。见 docs/模型接口.md。
    vision_url: str | None = None
    vision_model: str = ""
    vision_key: str | None = None

    # 语音转文字（docs/语音转文字.md）：Qwen3-ASR 的模型目录和 silero_vad.onnx 放在这里（默认在项目目录里，不看当前目录）
    models_dir: str = str(ROOT / "data" / "models")

    # 云端大模型（秘书网关用，见 docs/秘书网关.md）：OpenAI 格式的聊天接口，换一家只改这三项。
    # 默认 Gemini（型号 2026-12-09 在 Google 官方型号页核对：最强的是 gemini-4-carbon）。没配 key 时每一轮只在本机答。
    cloud_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    cloud_model: str = "gemini-4-carbon"
    cloud_key: str | None = None

    # 秘书网关的词典（换代号时先用它），用户用 Obsidian 改；不进 git。默认在项目目录里，不看当前目录
    dictionary: str = str(ROOT / "docs" / "词典.md")

    # 每天的总结写成文件放在这个文件夹（用户用 Obsidian 读 docs/），每天一个 YYYY-MM-DD.md
    diary_dir: str = "./docs/总结"

    # 一个来源超过多少小时没有新数据，就在 /v1/status 里标成 stale
    stale_hours: int = 24

    # 秘书 App 的入口（docs/秘书后台.md）：入口自己的钥匙放在这个目录（默认在项目目录里，不看当前目录）；
    # 外部地址（Cloudflare 子域名上的 …/lh）和本机地址写进配对的内容
    secretary_dir: str = str(ROOT / "data" / "secretary")
    # 办事（./do）正在办的放在哪：一件一个文件夹，办完都进了总账就没了。秘书后台往里写 noted.txt（记下了什么）
    errand_dir: str = str(ROOT / "data" / "errand")
    secretary_url: str | None = None
    secretary_local_url: str = "http://127.0.0.1:8091/lh"
    # 给同一台 Mac 上的 App 配对用的 Unix 套接字（secretary/pairing.py）。App 按自己的 bundle id 找它。
    # 正式的路径只在 from_env 里：测试自己建的 Settings 不给路径，入口就起不来，不会占掉正式的那个
    pair_socket: str | None = None
    # 推送（docs/秘书接口.md 第 4.4 节）：Team ID、iOS App 的 bundle id，每个环境的 Key ID 和 .p8 文件。没配就不发推送
    apns_team_id: str | None = None
    apns_topic: str | None = None
    apns_key_id_sandbox: str | None = None
    apns_key_file_sandbox: str | None = None
    apns_key_id_production: str | None = None
    apns_key_file_production: str | None = None
    # 秘书的“主动”（docs/秘书后台.md）：心跳只在这个时段里干活（这台 Mac 的时区，几点到几点，不含后一个钟点）；
    # 检查清单（用户用 Obsidian 改，不进 git）
    proactive_hours: str = "9-21"
    checklist: str = str(ROOT / "docs" / "检查清单.md")
    # 秘书记住的事（secretary/memory.py）：关于你、你的习惯两个文件，用户用 Obsidian 改，不进 git
    about_me: str = str(ROOT / "docs" / "关于我.md")
    habits: str = str(ROOT / "docs" / "我的习惯.md")

    # 删除（docs/删除.md）：只删图的规则（用户用 Obsidian 改，不进 git）；按时间段彻底删除时一起删 Screenpipe 那边的，
    # 调它的本机接口（和搬运器用同一个令牌）
    erase_rules: str = str(ROOT / "docs" / "删除规则.md")
    screenpipe_url: str = "http://127.0.0.1:3030"
    screenpipe_token: str | None = None

    max_batch_bytes: int = 64 * 1024 * 1024
    max_blob_bytes: int = 4 * 1024 * 1024 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        d = cls()

        return cls(
            dsn=env("LOCAL_HELPER_DSN", d.dsn),
            blob_backend=env("LOCAL_HELPER_BLOB_BACKEND", d.blob_backend),
            blob_dir=env("LOCAL_HELPER_BLOB_DIR", d.blob_dir),
            s3_endpoint=env("LOCAL_HELPER_S3_ENDPOINT"),
            s3_bucket=env("LOCAL_HELPER_S3_BUCKET", d.s3_bucket),
            s3_access_key=env("LOCAL_HELPER_S3_ACCESS_KEY"),
            s3_secret_key=env("LOCAL_HELPER_S3_SECRET_KEY"),
            s3_region=env("LOCAL_HELPER_S3_REGION", d.s3_region),
            embed_url=env("LOCAL_HELPER_EMBED_URL") or None,
            embed_key=env("LOCAL_HELPER_EMBED_KEY") or None,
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
            models_dir=env("LOCAL_HELPER_MODELS_DIR", d.models_dir),
            cloud_url=env("LOCAL_HELPER_CLOUD_URL") or d.cloud_url,
            cloud_model=env("LOCAL_HELPER_CLOUD_MODEL") or d.cloud_model,
            cloud_key=env("LOCAL_HELPER_CLOUD_KEY") or None,
            dictionary=env("LOCAL_HELPER_DICTIONARY", d.dictionary),
            diary_dir=env("LOCAL_HELPER_DIARY_DIR", d.diary_dir),
            stale_hours=int(env("LOCAL_HELPER_STALE_HOURS", str(d.stale_hours))),
            secretary_dir=env("LOCAL_HELPER_SECRETARY_DIR", d.secretary_dir),
            errand_dir=env("LOCAL_HELPER_ERRAND_DIR", d.errand_dir),
            secretary_url=env("LOCAL_HELPER_SECRETARY_URL") or None,
            secretary_local_url=env("LOCAL_HELPER_SECRETARY_LOCAL_URL", d.secretary_local_url),
            pair_socket=env("LOCAL_HELPER_PAIR_SOCKET",
                            str(Path.home() / "Library/Application Support/bid.smarttally.secretary/pair.sock")),
            apns_team_id=env("LOCAL_HELPER_APNS_TEAM_ID") or None,
            apns_topic=env("LOCAL_HELPER_APNS_TOPIC") or None,
            apns_key_id_sandbox=env("LOCAL_HELPER_APNS_KEY_ID_SANDBOX") or None,
            apns_key_file_sandbox=env("LOCAL_HELPER_APNS_KEY_FILE_SANDBOX") or None,
            apns_key_id_production=env("LOCAL_HELPER_APNS_KEY_ID_PRODUCTION") or None,
            apns_key_file_production=env("LOCAL_HELPER_APNS_KEY_FILE_PRODUCTION") or None,
            proactive_hours=env("LOCAL_HELPER_PROACTIVE_HOURS") or d.proactive_hours,
            checklist=env("LOCAL_HELPER_CHECKLIST", d.checklist),
            about_me=env("LOCAL_HELPER_ABOUT_ME", d.about_me),
            habits=env("LOCAL_HELPER_HABITS", d.habits),
            erase_rules=env("LOCAL_HELPER_ERASE_RULES", d.erase_rules),
            screenpipe_url=env("SCREENPIPE_URL") or d.screenpipe_url,
            screenpipe_token=env("SCREENPIPE_TOKEN") or None,
            max_batch_bytes=int(env("LOCAL_HELPER_MAX_BATCH_BYTES", str(d.max_batch_bytes))),
            max_blob_bytes=int(env("LOCAL_HELPER_MAX_BLOB_BYTES", str(d.max_blob_bytes))),
        )


def _unescape(v: str | None) -> str | None:
    """环境变量里写不了换行，用两个字符 \\n 代替。没设返回 None，设成空就是“不要前缀”。"""
    return None if v is None else v.replace("\\n", "\n")
