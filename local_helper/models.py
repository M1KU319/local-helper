"""哪件活用哪个本地模型，型号能做什么。

· 哪件活用哪个：只有一处说了算（Choice），记在 data/model-choice.json，由 `local-helper model` 改。每次问模型以前现读，常驻服务不用重启。
  没有这个文件时，全用 .env 里的 LOCAL_HELPER_VISION_MODEL。
· 型号能做什么（多长的上下文、能不能看图、有哪几档思考）：现问服务（GET /v1/models，vision.py），程序里不写。
  换一个没见过的型号，照服务说的用。

代码里只说是哪件活、想要多少思考，不写型号、上下文、档位的名字怎么对。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

JOBS = {                     # 哪几件活，local-helper model 照这里列
    "answer": "对话：定查什么、挑资料、在本机答",
    "errand": "./do、./ask",
    "judge": "办事时关卡的判断",
    "check": "办完了没有",
    "memory": "记住的事、学你改的",
    "remind": "提醒、跟进、口述备忘、检查清单",
    "privacy": "名字和私事、发出去以前再看一遍",
    "describe": "看图描述",
    "summary": "每小时、每天的总结",
    "scan": "后台扫名字",
}
HOME = "answer"              # 加载着哪个型号由它定：对话要随时能答
TURN = ("privacy", "memory", "remind")             # 对话的每一轮里也要做的
LIVE = ("answer", "errand", "judge", "check")      # 他正等着的几样：它们的型号加载着，后台不去换走

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")      # 思考档位，从少到多
THINK_TOKENS = 8192          # 会思考的请求多给的 token：max_tokens 把思考也算在内，不多给，回答就断在半截
PROMPT_TOKENS = 40_000       # 一个提示最多多长，上下文再大也不超过
FORMAT_TOKENS = 512          # 聊天的格式、Schema 占的
ANSWER_TOKENS = 32_000       # Qwen Code 平常一次给回答留多少


@dataclass(frozen=True)
class Model:
    """服务上的一个型号，照 /v1/models 说的。"""
    name: str
    context: int | None      # 提示、思考、回答加在一起最多多少 token
    images: bool | None      # 能不能看图，没说是 None
    efforts: tuple[str, ...]      # 服务说的几档。空的：没说能调
    default: str | None
    state: str               # loaded、loading、unloaded

    @classmethod
    def read(cls, d: dict) -> "Model":
        think, takes = d.get("reasoning") or {}, (d.get("architecture") or {}).get("input_modalities")
        return cls(d["id"], d.get("context_length") and int(d["context_length"]), ("image" in takes) if takes else None,
                   tuple(x for x in EFFORTS if x in (think.get("supported_efforts") or ())), think.get("default_effort"),
                   (d.get("status") or {}).get("value", ""))

    def effort(self, want: str) -> str | None:
        """想要这一档，写哪一档：有就用它，没有用最近的，一样近用少的。服务没说有哪几档：不写。"""
        at = EFFORTS.index(want)
        return min(self.efforts, key=lambda x: (abs(EFFORTS.index(x) - at), EFFORTS.index(x)), default=None)

    def thinking(self, want: str) -> int:
        """要给思考留多少 token：关得掉、也要关的是 0；关不掉的，想关也留。"""
        return 0 if self.effort(want) == "none" else THINK_TOKENS

    def room(self, answer: int, want: str) -> int:
        """提示最多多少 token：上下文减去回答、思考，不超过 PROMPT_TOKENS。"""
        left = PROMPT_TOKENS if self.context is None else min(PROMPT_TOKENS, self.context - answer - self.thinking(want))
        return left - FORMAT_TOKENS


@dataclass(frozen=True)
class Status:
    """服务现在的样子，照 /v1/status 说的。时刻都照服务自己的钟（秒）。"""
    model: str               # 加载着的、正在加载的；没加载时写的是默认的那个
    loaded: bool             # 加载好了，没在换走
    moving: bool             # 正在加载、换型号
    busy: int                # 有几个请求在跑、在排队
    last: float              # 上一个请求的时刻
    now: float

    @classmethod
    def read(cls, d: dict) -> "Status":
        moving = bool(d["loading"] or d["swap"])
        return cls(d["model"], bool(d["loaded"]) and not moving, moving, int(d["activity"]["in_flight"]) + int(d["concurrency"]["queued"]),
                   float(d["activity"]["last_request_at"] or 0), float(d["started"]) + float(d["uptime_s"]))


def qwen_code(m: Model, url: str, key: str | None) -> dict:
    """给 Qwen Code（./ask、./do）的设置：用哪个型号、它的上下文和几档思考，照服务说的（到时候它自己压缩，不会超）。
    它不认 keep-alive，平常 4 分钟没来字、一个请求满 15 分钟就当断了：排队加换型号会超，所以放宽到半小时没来字才算，不限一共多久。
    它给回答（连思考）留 ANSWER_TOKENS，又把汉字数少了：上下文不大的型号，长提示加上这些就超了、被拒。所以回答最多占上下文的四分之一。"""
    think = [x for x in m.efforts if x in ("low", "medium", "high", "xhigh", "max")]         # 它认得的几档
    reasoning = {"thinking": True, "efforts": think, **({"defaultEffort": m.default} if m.default in think else {}), "profile": "openai-effort",
                 "disableField": "reasoning_effort", **({} if "none" in m.efforts else {"canDisable": False})}
    most = {"QWEN_CODE_MAX_OUTPUT_TOKENS": str(m.context // 4)} if m.context and m.context // 4 < ANSWER_TOKENS else {}
    return {"$version": 4, "env": {"LOCAL_BASALT_KEY": key or "local-basalt", "QWEN_STREAM_IDLE_TIMEOUT_MS": "1800000", "QWEN_STREAM_MAX_LIFETIME_MS": "0", **most},
            "model": {"name": m.name}, "modelProviders": {"openai": [{
        "id": m.name, "name": f"{m.name} (Basalt)", "baseUrl": url, "envKey": "LOCAL_BASALT_KEY",
        "capabilities": {"vision": bool(m.images), **({"reasoning": reasoning} if think else {})},
        "generationConfig": {"modalities": {"image": bool(m.images), "pdf": bool(m.images)}, **({"contextWindowSize": m.context} if m.context else {})}}]}}


class Choice:
    """哪件活用哪个型号。文件：{"default": 型号, "jobs": {活: 型号}}；没单独定的活用 default，没有 default 用 .env 里的那个（start）。"""

    def __init__(self, path: Path | None, start: str):
        self.path, self.start = path, start

    def read(self) -> dict:
        saved = json.loads(self.path.read_text()) if self.path is not None and self.path.exists() else {}
        return {"default": None, "jobs": {}, **saved}

    def of(self, job: str) -> str:
        if job not in JOBS:
            raise ValueError(f"没有「{job}」这件活")
        now = self.read()
        return now["jobs"].get(job) or now["default"] or self.start

    def use(self, name: str, job: str | None = None) -> None:
        """这件活改用它；不说哪件，全用它，单独定过的也跟着。"""
        now = self.read()
        self._write({"default": name, "jobs": {}} if job is None else now | {"jobs": now["jobs"] | {job: name}})

    def reset(self, job: str | None = None) -> None:
        """这件活不再单独定；不说哪件，全回到 .env 里的那个。"""
        now = self.read()
        self._write({"default": None, "jobs": {}} if job is None else now | {"jobs": {k: v for k, v in now["jobs"].items() if k != job}})

    def _write(self, now: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(now, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, self.path)
