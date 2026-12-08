"""给秘书的只读工具：一个 stdio 的 MCP 服务。

每个工具调一个本机读接口（见 api.py），把接口返回的 JSON 原样交给模型。
screen_timeline 例外：一小时的屏幕帧有两百多条、八十多万字，模型一次读不下（Qwen Code 超过 2.5 万字的工具结果
只给模型看开头），所以它把连续在同一个 App、同一个窗口的帧并成一段再交出去。片段投影器做好后改成查片段。

登记在项目根目录的 .mcp.json（Claude Code 和 Qwen Code 都读它），在项目根目录启动：

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python -m local_helper.mcp_server

环境变量：LOCAL_HELPER_URL（接口地址）、LOCAL_HELPER_READ_TOKEN（只读令牌，
`local-helper token --name secretary --scopes read` 发的）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Annotated

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

READ_ONLY = ToolAnnotations(read_only_hint=True)
FRAMES = 1000          # screen_timeline 一次最多看多少帧（/v1/records 的上限）
GAP_SECONDS = 120      # 同一个窗口里两帧隔得比这久（Screenpipe 画面不动时每 30 秒补一帧），算两段

INSTRUCTIONS = """local-helper 是用户自己的数据记录：Mac 屏幕（来源 mac:screen，每一帧记着 App、窗口、网址、屏幕上的字），
以后还有邮件、笔记、iPhone 上的数据。用户问自己做过什么、看过什么、某件事的细节时，先用这些工具查，不要猜。
回答时：说清数据截至什么时候（结果里的 freshness：last_event 是最新一条数据的时间，last_received 是最后一次收到数据的时间）；
给出依据的记录编号 seq。接口里的时间都是 UTC，这台电脑的本地时间是 UTC{offset}。"""

TIME = "ISO 时间（如 2026-12-08T20:00:00Z，不写时区按 UTC）或毫秒时间戳"
Time = Annotated[str | None, Field(description=TIME)]


def build(http: httpx.Client) -> MCPServer:
    """http：base_url 指向接口、默认带着只读令牌的客户端。"""
    offset = datetime.now().astimezone().strftime("%z")
    server = MCPServer("local-helper", instructions=INSTRUCTIONS.format(offset=f"{offset[:3]}:{offset[3:]}"))

    def get(path: str, **params) -> str:
        r = http.get(path, params={k: v for k, v in params.items() if v is not None})
        if r.is_error:
            raise ToolError(f"HTTP {r.status_code}: {r.text}")
        return r.text

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def status() -> str:
        """现在几点（server_time，UTC）、有哪些数据来源、每个来源最后收到数据是什么时候、各个索引追到哪儿了。
        回答问题前先调一次：知道现在的时间和数据截至什么时候。"""
        return get("/v1/status")

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def search(
        q: Annotated[str, Field(description="要找的词或一句话，中英文都行")],
        start: Time = None,
        end: Time = None,
        kind: Annotated[str | None, Field(description="只找这些种类，逗号分隔，如 screen.frame、email、note")] = None,
        source: Annotated[str | None, Field(description="只找这个来源，如 mac:screen")] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> str:
        """按关键词（配了向量模型时也按意思）检索所有带文字的记录：屏幕上出现过的字、邮件、笔记……
        可以只找某个时间段（start 到 end）。每条结果有 seq、时间、来源、种类和一小段原文；要看全文用 get_record。
        必须有关键词；只想知道某段时间在干什么，用 screen_timeline。"""
        return get("/v1/search", q=q, kind=kind, source=source, limit=limit, **{"from": start, "to": end})

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_record(seq: Annotated[int, Field(description="记录编号，来自 search 或 screen_timeline 的结果")]) -> str:
        """取一条记录的全部内容：时间、来源、种类、payload（屏幕帧的 App、窗口、网址和屏幕上的全部文字；邮件、笔记的内容）、
        附带的文件（截图、邮件原文）的指纹、这条记录的各个版本。"""
        return get(f"/v1/records/{seq}")

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def screen_timeline(start: Annotated[str, Field(description=TIME)], end: Time = None) -> str:
        """某段时间里屏幕上依次是什么：用户问“我刚才 / 某段时间在电脑上看了什么、干了什么”时用。
        连续在同一个 App、同一个窗口（和同一个网址）的帧并成一段，每段给开始和结束时间、帧数、第一帧和最后一帧的 seq。
        这里没有屏幕上的字：要知道某段具体在看什么，用 get_record 看那段里的帧（first_seq 到 last_seq 之间任选）。
        一次最多看 1000 帧，超过时结果里有 more，照它说的接着查。"""
        data = json.loads(get("/v1/records", kind="screen.frame", order="asc", limit=FRAMES,
                              **{"from": start, "to": end}))
        runs: list[dict] = []
        for r in data["records"]:
            p, t = r["payload"], r["t_event"]
            last = runs[-1] if runs else None
            if (last and (last["app"], last["window"], last["url"]) == (p["app"], p["window"], p["url"])
                    and (datetime.fromisoformat(t) - datetime.fromisoformat(last["end"])).total_seconds() <= GAP_SECONDS):
                last.update(end=t, frames=last["frames"] + 1, last_seq=r["seq"])
            else:
                runs.append({"start": t, "end": t, "frames": 1, "first_seq": r["seq"], "last_seq": r["seq"],
                             "app": p["app"], "window": p["window"], "url": p["url"]})
        out = {"frames": len(data["records"]), "runs": runs, "freshness": data["freshness"]}
        if len(data["records"]) == FRAMES:
            out["more"] = f"只看了前 {FRAMES} 帧，到 {runs[-1]['end']}；后面的用 start={runs[-1]['end']} 接着查"
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"))

    return server


def main() -> None:
    http = httpx.Client(base_url=os.environ["LOCAL_HELPER_URL"], timeout=60,
                        headers={"Authorization": f"Bearer {os.environ['LOCAL_HELPER_READ_TOKEN']}"})
    build(http).run()


if __name__ == "__main__":
    main()
