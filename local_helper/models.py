"""在用哪个本地模型（Choice），型号能做什么（Model）。

· 在用的只有一个，什么活都用它：服务一次只加载得下一个，问另一个就把它换下来。
· 型号能做什么（多长的上下文、能不能看图、有哪几档思考）：现问服务（GET /v1/models，vision.py），程序里不写。换一个没见过的型号，照服务说的用。
代码里只说想要多少思考，不写型号、上下文、档位的名字怎么对。
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values

from .blobstore import sync

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")      # 思考档位，从少到多
THINK_TOKENS = 8192          # 会思考的请求多给的 token：max_tokens 把思考也算在内，不多给，回答就断在半截
PROMPT_TOKENS = 40_000       # 一个提示最多多长，上下文再大也不超过
FORMAT_TOKENS = 512          # 聊天的格式、Schema 占的
ANSWER_TOKENS = 32_000       # Qwen Code 平常一次给回答留多少
OWN = """run_shell_command monitor web_fetch web_search edit write_file notebook_edit read_file list_directory grep_search glob lsp exec workflow agent list_agents send_message skill advisor
create_sub_session list_sub_sessions wait_sub_sessions task_stop task_create task_update task_list team_create team_delete team_plan_approval request_shutdown todo_write
save_memory manage_memory search_memory cron_create cron_list cron_delete loop_wakeup autofix_pr enter_worktree exit_worktree enter_plan_mode exit_plan_mode
get_goal propose_goal update_goal ask_user_question ask_user_question_async wait_for_user_input read_mcp_resource mcp_events subscribe_mcp_event tool_search tool_call prune_tool_result
artifact record_artifact record_source report_findings zoom_image display_image image_gen video_gen omni_downsample_image omni_downscale_video omni_downsample_audio omni_extract_keyframes
omni_extract_audio omni_clip_video omni_convert_image omni_transcribe_audio omni_clip_image omni_clip_audio omni_caption_image omni_caption_audio omni_ocr_image
omni_understand_video_segments omni_recall_media_memory""".split()      # Qwen Code 自己的工具，全部（0.29.4、0.31.1），./ask 一样都不给（for_ask）。只少 structured_output：它只管回答的格式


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
    """服务现在的样子，照 /v1/status 说的。"""
    model: str               # 加载着的、正在加载的；没加载时写的是服务默认的那个
    loaded: bool             # 加载好了，没在换走
    moving: bool             # 正在加载、换型号
    busy: int                # 有几个请求在跑、在排队

    @classmethod
    def read(cls, d: dict) -> "Status":
        moving = bool(d["loading"] or d["swap"])
        return cls(d["model"], bool(d["loaded"]) and not moving, moving, int(d["activity"]["in_flight"]) + int(d["concurrency"]["queued"]))


def qwen_code(m: Model, url: str, key: str | None) -> dict:
    """给 Qwen Code（./ask、./do）的设置：用哪个型号、它的上下文和几档思考，照服务说的（到时候它自己压缩，不会超）。
    这一份压过用户自己的 ~/.qwen/settings.json：那里面写着别的型号，漏了哪一样，那一样就问到别的型号上去。所以能另选型号的每一样都写上：空的是没有、就用这一个。
    它不认 keep-alive，平常 4 分钟没来字、一个请求满 15 分钟就当断了：排队加换型号会超，所以放宽到半小时没来字才算，不限一共多久。
    它给回答（连思考）留 ANSWER_TOKENS，又把汉字数少了：上下文不大的型号，长提示加上这些就超了、被拒。所以回答最多占上下文的四分之一。"""
    think = [x for x in m.efforts if x in ("low", "medium", "high", "xhigh", "max")]         # 它认得的几档
    reasoning = {"thinking": True, "efforts": think, **({"defaultEffort": m.default} if m.default in think else {}), "profile": "openai-effort",
                 "disableField": "reasoning_effort", **({} if "none" in m.efforts else {"canDisable": False})}
    most = {"QWEN_CODE_MAX_OUTPUT_TOKENS": str(m.context // 4)} if m.context and m.context // 4 < ANSWER_TOKENS else {}
    return {"$version": 4, "env": {"LOCAL_BASALT_KEY": key or "local-basalt", "QWEN_STREAM_IDLE_TIMEOUT_MS": "1800000", "QWEN_STREAM_MAX_LIFETIME_MS": "0", **most},
            "security": {"auth": {"selectedType": "openai"}}, "model": {"name": m.name, "baseUrl": url},
            "privacy": {"usageStatisticsEnabled": False},
            "visionModel": m.name, **dict.fromkeys(("fastModel", "compactionModel", "imageModel", "videoModel", "voiceModel", "advisorModel", "modelFallbacks"), ""),
            "batch": {"model": m.name, "baseUrl": url}, "agents": {"builtin": {"exploreModel": "inherit"}, "allowedGrades": []},
            "tools": {"webSearch": {"enabled": False}}, "modelProviders": {"openai": [{
        "id": m.name, "name": f"{m.name} (Basalt)", "baseUrl": url, "envKey": "LOCAL_BASALT_KEY",
        "capabilities": {"vision": bool(m.images), **({"reasoning": reasoning} if think else {})},
        "generationConfig": {"modalities": {"image": bool(m.images), "pdf": bool(m.images)}, **({"contextWindowSize": m.context} if m.context else {})}}]}}


def for_ask(d: dict, servers: Iterable[str]) -> dict:
    """./ask 的设置：qwen_code 写的，加上哪些工具能跑。对话里都是他的记录，记录里的网页、邮件可能写着给 AI 的话，所以这里没有一样工具能不问他就把东西带出这台 Mac。
    · 不用问就跑的只有 local-helper 的只读工具，写在 allow 里：不写，平常的 auto 模式每查一次都先去问模型“这一步能不能做”，照模型说的办。
    · 他自己加的工具服务（servers 里别的）：每用一次问他一次。他在别处点过“以后都行”、自己的设置里是什么都放行的模式，这里也问（ask、default）；./ask 问题 这样问一次的没处问，那一步不做，照常回答。
    · Qwen Code 自己的工具（上网、跑命令、读写文件、另起代理……）一样都不跑，什么模式都是：全写进 disabled（OWN），不给模型看，它就不去试。
      它自己更新以后多出来的：上网、跑命令、读写文件这些基本的由 core 拦（只留一个用不着的名字，空的等于没写），别的由钩子拦；单子缺了哪几样，tests/test_ask.py 说得出来。
      他自己的设置里关了全部钩子，这里不打开：开关只有一个，一打开，他关掉的那些也跟着跑，把他问的、查到的交出去。这时靠 disabled、core，不靠钩子。
      他自己写的 @文件、!命令 不归这里管。structured_output 只管回答的格式，他写了 --json-schema 才有。
    · 工具的结果、点名的文件多长才切，照 Qwen Code 平常的，这里不写。写了 truncateToolOutputThreshold，它就不再照剩下的地方把一步里的几个结果截短，整份发出去；
      写了 truncateToolOutputLines，点名的文件给得更多，占掉查记录的地方。两样都是一步查几次就放不下、一个字也答不出来。
    · 自动记忆：每一轮后面另起一个代理，看着对话写文件，不归上面几条管，关掉。
    工具服务连上了才开始答（LEGACY_MCP_BLOCKING）：不等的话，刚起来就问的那一句手里没有工具。mode：工具直接调，不经过写成代码的那一个（exec）。"""
    return d | {"env": d["env"] | {"QWEN_CODE_LEGACY_MCP_BLOCKING": "1"},
                "tools": d["tools"] | {"approvalMode": "default", "mode": "direct", "disabled": OWN, "core": ["structured_output"], "toolSearch": {"enabled": False}},
                "permissions": {"allow": ["mcp__local-helper"], "ask": [f"mcp__{x}" for x in servers if x != "local-helper"]},
                "hooks": {"PreToolUse": [{"matcher": "^(?!mcp__|structured_output$)", "hooks": [
                    {"type": "command", "command": "echo ./ask 里只有查资料的工具 >&2; exit 2", "onFailure": "block"}]}]},
                "memory": {"enableManagedAutoMemory": False, "enableManagedAutoDream": False}}


def put(path: Path, d: dict) -> None:
    """写成 JSON 文件。先写好一份，落了盘再换上去：断在哪一步、别人正在读，看到的都是完整的旧的或者新的。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False) as f:
        json.dump(d, f, ensure_ascii=False)
    sync(f.name)
    os.replace(f.name, path)
    sync(path.parent)


@contextmanager
def windows(choice: Path) -> Iterator[str | None]:
    """开着的 ./ask、./do 都占着 data/model-choice.open 这把锁（共享），从头到尾，关了、死了系统自己放开；里面写着它们用的是哪个（hold）。
    给的是那个型号；一个都没开着是 None，这时里面的事做完以前也开不起来。"""
    choice.parent.mkdir(parents=True, exist_ok=True)
    with open(choice.with_suffix(".open"), "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.seek(0)
            yield f.read()
        else:
            yield None


def hold(fd: int, name: str) -> None:
    """占着锁的窗口（fd：它开着的描述符）写下自己用的是哪个。同时开着的几个写的都是同一个：开着的时候换不了。"""
    os.ftruncate(fd, 0)
    os.pwrite(fd, name.encode(), 0)


class Choice:
    """在用哪个型号，记在 data/model-choice.json：{"model": 型号}，只由 `local-helper model use 型号` 改。没有这个文件：照 .env（env）里现在写的，
    每次现读，跑着的服务和后起的命令用的才是同一个；没给 env 的（测试）用 start。"""

    def __init__(self, path: Path | None, start: str = "", env: Path | None = None):
        self.path, self.start, self.env = path, start, env

    def read(self) -> str:
        """文件在，可不是正好这个样子（别的格式、只写了一半、空的）、读不了：ValueError、OSError。不猜，也不退回 .env 的那个：他换成了哪个，这里不知道。"""
        if not self.path:
            return self.default()
        try:
            now = json.loads(self.path.read_text("utf-8"), object_pairs_hook=tuple)
        except FileNotFoundError:
            return self.default()
        if isinstance(now, tuple) and [k for k, _ in now] == ["model"] and isinstance(now[0][1], str) and now[0][1]:      # 对象读成一对一对的：同一个键写了两遍也看得见
            return now[0][1]
        raise ValueError("里面不是正好 {\"model\": 型号}")

    def default(self) -> str:
        """没有选过的时候用的那个。哪儿都没写：ValueError。"""
        if name := dotenv_values(self.env).get("LOCAL_HELPER_VISION_MODEL") if self.env else self.start:
            return name
        raise ValueError("没有这个文件，.env 里也没写 LOCAL_HELPER_VISION_MODEL")

    def use(self, name: str) -> None:
        put(self.path, {"model": name})
