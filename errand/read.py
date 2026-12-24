"""一次调用让它看到了什么：总账每一条记录里的 read（docs/protocol.md「办事」）。gate.py 用。只看编号和路径，不留内容。"""

from __future__ import annotations

import json
import os
import re

import command

READ = {"cat", "head", "tail", "wc", "stat", "file", "ls", "shasum", "mdls", "du", "diff"}                      # 后面跟着的都是文件、文件夹
NONE = {"pwd", "date", "df", "which", "echo"}                                                                  # 不看文件


def seen(tool: str, a: dict, shown: str | None, id: str, cwd: str) -> list[str]:
    """记住的事是编号（f3、h1）；总账里的是 r<编号>，屏幕时间线一段里的几帧是 r250-270，总结没有编号，写 screen:<从>/<到>；本机的文件、文件夹是 file:<全路径>；
    命令读了哪些文件认不出的是 run:<那次调用的编号>。shown：给它看的那段；太长的中间截掉了，截掉的没看到，不算。"""
    match tool:
        case "about_me" | "my_habits":
            got = json.loads(shown)
            return [e["id"] for e in got.get("facts", got.get("habits"))]
        case "search":
            return [f"r{n}" for n in dict.fromkeys(re.findall(r'(?<!\\)"seq":\s*(\d+)', shown))]
        case "get_record":
            return [f"r{a['seq']}"]
        case "screen_timeline":
            return [f"r{n}" for x in re.findall(r'(?<!\\)"seqs":\s*"([\d,-]+)"', shown) for n in x.split(",")]
        case "screen_summaries":
            return [f"screen:{a['start']}/{a.get('end') or ''}"]
        case "read_file":
            return [f"file:{a['file_path']}"]
        case "grep_search" | "glob":
            return [f"file:{os.path.join(cwd, a.get('path') or '')}"]
        case "run":
            at = files(a["command"])
            return [f"run:{id}"] if at is None else [f"file:{x}" for x in at]
    return []


def files(text: str) -> list[str] | None:
    """只是看的命令看了哪几个文件、文件夹。每一个都写着全路径才说得出，别的是 None。"""
    if not command.looks_only(text) or re.search(r"[*?\[{$]", text):
        return None
    parts: list[list[str]] = [[]]
    for w in command.split(text):
        if re.fullmatch(r"[|&;]+", w):
            parts.append([])
        else:
            parts[-1].append(w)
    out = []
    for n, (name, *rest) in enumerate(parts):
        at = [w for w in rest if not re.fullmatch(r"-.*|\d+", w)]
        if name in NONE:
            continue
        if name not in READ or not all(re.match(r"/|~(?:/|$)", w) for w in at) or not at and (not n or name in ("ls", "du")):      # 接在 | 后面的 head、wc 看的是前面那段的输出
            return None
        out += map(os.path.expanduser, at)
    return out
