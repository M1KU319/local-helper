"""全部配置都从环境变量读，只有用哪个本地模型不看环境变量（Settings.model_choice、model_env）。写的是相对路径的（文件库、日记、词典、钥匙……），按项目目录算，不看是在哪个目录里跑的命令：
在别的目录里跑彻底删除、建提醒，动的是同一个文件库。"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent      # 项目目录

# 他的文件、程序的文件在哪儿：环境变量 → （Settings 的哪一项，没写时在哪儿）。只有 from_env 用这张表：自己建的 Settings（测试）没给的是 None，
# 用到就报错，不会碰到他的词典、文件库，不会占掉正式的那个套接字
PATHS: dict[str, tuple[str, str | None]] = {
    "LOCAL_HELPER_BLOB_DIR": ("blob_dir", "data/archive"),
    "LOCAL_HELPER_MODELS_DIR": ("models_dir", "data/models"),
    "LOCAL_HELPER_MODEL_CHOICE": ("model_choice", "data/model-choice.json"),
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
    """主目录：.env、在用哪个型号只记在那儿。git worktree（子代理、评测在里面跑）的主目录是它从哪儿来的那一个；别的就是项目目录自己。"""
    git = ROOT / ".git"
    return (ROOT / git.read_text().split(":", 1)[1].strip()).resolve().parents[2] if git.is_file() else ROOT


def _mail_grants(raw: str | None) -> tuple[tuple[str, str, str], ...]:
    """Explicit (source, collector, paired App) grants. Never infer one from a mailbox name."""
    rows = json.loads(raw or "[]")
    if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) != 3 or
                                         not all(isinstance(x, str) and x.strip() for x in row) for row in rows):
        raise ValueError("LOCAL_HELPER_MAIL_WATCH_GRANTS requires [source, collector, paired device] triples")
    return tuple(tuple(row) for row in rows)


@dataclass(frozen=True)
class Settings:
    dsn: str = "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper"

    blob_dir: str | None = None              # 文件库：本机的一个目录，要先建好（docs/mac.md）；不在就报错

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

    # 本地模型：OpenAI 格式的聊天接口（/v1），Windows 上的 Basalt；看状态也在 /v1 下。没配时描述和总结整个不启动、不连网，别的投影器照常。
    # 在用哪个型号记在 model_choice 这个文件里，由 `local-helper model use` 改（models.py）；没有这个文件时照 model_env 这个文件（.env）里写的 LOCAL_HELPER_VISION_MODEL。
    # 环境变量里的 LOCAL_HELPER_VISION_MODEL 不看：终端里以前读进来的旧型号，一问就把在用的挤下去。见 docs/模型接口.md。
    vision_url: str | None = None
    model_choice: str | None = None
    model_env: str | None = None
    vision_key: str | None = None

    # 语音转文字（docs/语音转文字.md）：Qwen3-ASR 的模型目录和 silero_vad.onnx 放在这里
    models_dir: str | None = None

    # 云端大模型（秘书网关用，见 docs/秘书网关.md）：OpenAI 格式的聊天接口，换一家只改这三项。
    # 默认 Gemini（型号 2026-12-09 在 Google 官方型号页核对：最强的是 gemini-4-carbon）。没配 key 时每一轮只在本机答。
    cloud_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    cloud_model: str = "gemini-4-carbon"
    cloud_key: str | None = None
    # ./do 遇到难题问 Gemini 用的命令行（Antigravity 的 agy，docs/秘书.md）。没配就没有这个工具
    agy: str | None = None

    # 秘书网关的词典（换代号时先用它），用户用 Obsidian 改；不进 git
    dictionary: str | None = None

    # 每天的总结写成文件放在这个文件夹（用户用 Obsidian 读 docs/），每天一个 YYYY-MM-DD.md
    diary_dir: str | None = None

    # 一个来源超过多少小时没有新数据，就在 /v1/status 里标成 stale
    stale_hours: int = 24

    # 秘书 App 的入口（docs/秘书后台.md）：入口自己的钥匙放在这个目录；
    # 外部地址（Cloudflare 子域名上的 …/lh）和本机地址写进配对的内容
    secretary_dir: str | None = None
    # 办事（./do）正在办的放在哪：一件一个文件夹，办完都进了总账就没了。秘书后台往里写 noted.txt（记下了什么）
    errand_dir: str | None = None
    secretary_url: str | None = None
    secretary_local_url: str = "http://127.0.0.1:8091/lh"
    # 给同一台 Mac 上的 App 配对用的 Unix 套接字（secretary/pairing.py）。App 按自己的 bundle id 找它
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
    mail_watch_grants: tuple[tuple[str, str, str], ...] = ()
    checklist: str | None = None
    # 秘书记住的事（secretary/memory.py）：关于你、你的习惯两个文件，用户用 Obsidian 改，不进 git
    about_me: str | None = None
    habits: str | None = None

    # 删除（docs/删除.md）：只删图的规则（用户用 Obsidian 改，不进 git）；按时间段彻底删除时一起删 Screenpipe 那边的，
    # 调它的本机接口（和搬运器用同一个令牌）
    erase_rules: str | None = None
    screenpipe_url: str = "http://127.0.0.1:3030"
    screenpipe_token: str | None = None

    max_batch_bytes: int = 64 * 1024 * 1024
    max_blob_bytes: int = 4 * 1024 * 1024 * 1024

    @property
    def sends_out(self) -> bool:
        """有没有一条路能把他的东西发出这台 Mac：云端的 key、agy，配了一样就算。都没配：后台不找名字、不判断名字（worker.py、secretary/names.py），
        判出来的主要是给换代号用的，却要占着唯一的本机模型。"""
        return bool(self.cloud_key or self.agy)

    @classmethod
    def from_env(cls, env: Mapping[str, str | None] = os.environ) -> "Settings":
        env = env.get
        d, main = cls(), home()
        return cls(
            **{f: v and str((main if f == "model_choice" else ROOT) / v) for name, (f, default) in PATHS.items() for v in [env(name) or default]},      # v 是绝对路径时就是它自己
            model_env=str(main / ".env"),
            dsn=env("LOCAL_HELPER_DSN", d.dsn),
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
            vision_key=env("LOCAL_HELPER_VISION_KEY") or None,
            cloud_url=env("LOCAL_HELPER_CLOUD_URL") or d.cloud_url,
            cloud_model=env("LOCAL_HELPER_CLOUD_MODEL") or d.cloud_model,
            cloud_key=env("LOCAL_HELPER_CLOUD_KEY") or None,
            agy=env("LOCAL_HELPER_AGY") or None,
            stale_hours=int(env("LOCAL_HELPER_STALE_HOURS", str(d.stale_hours))),
            secretary_url=env("LOCAL_HELPER_SECRETARY_URL") or None,
            secretary_local_url=env("LOCAL_HELPER_SECRETARY_LOCAL_URL", d.secretary_local_url),
            apns_team_id=env("LOCAL_HELPER_APNS_TEAM_ID") or None,
            apns_topic=env("LOCAL_HELPER_APNS_TOPIC") or None,
            apns_key_id_sandbox=env("LOCAL_HELPER_APNS_KEY_ID_SANDBOX") or None,
            apns_key_id_production=env("LOCAL_HELPER_APNS_KEY_ID_PRODUCTION") or None,
            proactive_hours=env("LOCAL_HELPER_PROACTIVE_HOURS") or d.proactive_hours,
            mail_watch_grants=_mail_grants(env("LOCAL_HELPER_MAIL_WATCH_GRANTS")),
            screenpipe_url=env("SCREENPIPE_URL") or d.screenpipe_url,
            screenpipe_token=env("SCREENPIPE_TOKEN") or None,
            max_batch_bytes=int(env("LOCAL_HELPER_MAX_BATCH_BYTES", str(d.max_batch_bytes))),
            max_blob_bytes=int(env("LOCAL_HELPER_MAX_BLOB_BYTES", str(d.max_blob_bytes))),
        )


def _unescape(v: str | None) -> str | None:
    """环境变量里写不了换行，用两个字符 \\n 代替。没设返回 None，设成空就是“不要前缀”。"""
    return None if v is None else v.replace("\\n", "\n")
