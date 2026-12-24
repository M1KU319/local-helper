"""给秘书的只读工具：一个 stdio 的 MCP 服务。

每个工具调一个本机读接口（见 api.py），把接口返回的 JSON 原样交给模型。
两个例外，都把结果压小：
  · screen_timeline 读 /v1/segments（屏幕片段），每段只留时间、App、窗口、网址、帧数、帧编号和看图描述
    （一句话 what、几条细节 details），帧编号写成 250-270 这样的区间。
  · screen_summaries 读 /v1/summaries（每小时、每天的总结），时间块写成“20:14–20:30 标题”一行一个。
about_me、my_habits 读秘书记住的事（/v1/memory/facts、/v1/memory/habits）：本机用，真名，不换代号。
结果最多 2.4 万字，多了只给前面的并说明从哪儿接着查：Qwen Code 把超过 2.8 万字符的工具结果砍到 2 千字符。

登记在项目根目录的 qwen-mcp.json（只给本机的 Qwen Code；不叫 .mcp.json，Claude Code 就不会自动带上），在项目根目录启动：

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python -m local_helper.mcp_server

环境变量：LOCAL_HELPER_URL（接口地址）、LOCAL_HELPER_READ_TOKEN（只读令牌，
`local-helper token --name secretary --scopes read` 发的）。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from typing import Annotated

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

READ_ONLY = ToolAnnotations(read_only_hint=True)
SEGMENTS = 200         # screen_timeline 一次向接口要多少段
SUMMARIES = 200        # screen_summaries 一次向接口要多少条
LIMIT = 24_000         # screen_timeline 的结果最多多少字（Qwen Code 把超过 2.8 万字符的工具结果砍到 2 千字符）

INSTRUCTIONS = """local-helper 是用户自己的数据记录：Mac 屏幕（来源 mac:screen，每一帧记着 App、窗口、网址、屏幕上的字），
以后还有邮件、笔记、iPhone 上的数据。用户问自己做过什么、看过什么、某件事的细节时，先用这些工具查，不要猜。
回答时：说清数据截至什么时候（结果里的 freshness：last_event 是最新一条数据的时间，last_received 是最后一次收到数据的时间）；
给出依据的记录编号 seq。接口里的时间都是 UTC，这台电脑的本地时间是 UTC{offset}。"""

TIME = "ISO 时间（如 2026-12-08T20:00:00Z，不写时区按 UTC）或毫秒时间戳"
Time = Annotated[str | None, Field(description=TIME)]


def spans(seqs: list[int]) -> str:
    """[250, 251, 252, 260] → "250-252,260"。"""
    out, first = [], seqs[0]
    for prev, cur in zip(seqs, seqs[1:] + [None]):
        if cur != prev + 1:
            out.append(str(first) if first == prev else f"{first}-{prev}")
            first = cur
    return ",".join(out)


def _fit(items: list[dict], out: dict, key: str, start: str, most: int) -> str:
    """把 items 的前 most 条放进 out[key]，放到 LIMIT 字为止；没放完的，在 more 里说从哪儿接着查（x[start]）。"""
    out[key] = []
    size = len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) + 200   # 200：留给 more
    for x in items[:most]:
        size += len(json.dumps(x, ensure_ascii=False, separators=(",", ":"))) + 1
        if size > LIMIT:
            break
        out[key].append(x)
    if len(out[key]) < len(items):
        n = len(out[key])
        out["more"] = f"只给了前 {n} 条；后面的用 start={items[n][start]} 接着查"
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _blocks(blocks: list[dict] | None) -> list[str] | None:
    return None if blocks is None else [f"{b['start']}–{b['end']} {b['title']}" for b in blocks]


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
        kind: Annotated[str | None, Field(description="只找这些种类，逗号分隔，如 screen.segment（屏幕）、screen.message（对话消息）、voice.transcript（口述备忘的文字）、errand.doc（替用户在网上办过的事）、email、note")] = None,
        source: Annotated[str | None, Field(description="只找这个来源，如 mac:screen")] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> str:
        """按关键词（配了向量模型时也按意思）检索所有带文字的记录：屏幕上出现过的字、屏幕片段的看图描述、邮件、笔记……
        可以只找某个时间段（start 到 end，按开始时间筛）。每条结果有 seq、时间、来源、种类和一小段原文；要看全文用 get_record。
        屏幕上的字按片段找（kind 是 screen.segment，一段是同一个窗口里连续的几帧，最长 10 分钟）；
        模型看截图给每段写的描述另成一条（kind 是 screen.description）。两种都有：t_event 到 t_end 是这段的起止时间，
        app、window、url、这段里每一帧的 seq（frames），和这段的描述 description（what 一句话、details 细节、entities 专有名词）。
        聊天类 App（现在是 Claude）窗口里的每条消息另成一条（kind 是 screen.message）：title 是对话的标题，
        正文是“谁：说了什么”（[user] 是用户自己），t_event 是第一次在屏幕上看到它的时间；全文用 get_record 看。
        用户在手机上录的口述备忘，Mac 上转出的文字另成一条（kind 是 voice.transcript）：seq 是那条备忘，t_event 是开始录的时刻；
        title 是文字里读音和用户词典里的名字一样的那几个名字（词典的写法；转写常把人名写成同音字），没有就空；
        全文和每段的起止秒数用 get_record 看。
        替用户在网上办过的事（填表这类）一件一篇（kind 是 errand.doc）：title 是哪个网站、哪张表；正文是每一格填了什么、依据是什么，
        和停下来问过用户什么；整篇用 get_record 看。问“上次那张表里某一格填的什么”就找它。
        必须有关键词；只想知道某段时间在干什么，用 screen_timeline。"""
        return get("/v1/search", q=q, kind=kind, source=source, limit=limit, **{"from": start, "to": end})

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_record(seq: Annotated[int, Field(description="记录编号：search 结果的 seq 或 frames，screen_timeline 的 seqs")]) -> str:
        """取一条记录的全部内容：时间、来源、种类、payload（屏幕帧的 App、窗口、网址和屏幕上的全部文字；邮件、笔记的内容）、
        附带的文件（邮件原文；早期的屏幕帧带着截图）的指纹、这条记录的各个版本。
        屏幕帧的截图：早期的帧在 blobs 里；之后的帧在 video 里（所在 MP4 段的 seq 和第几帧），刚截的帧还没压进 MP4 时 video 为空。
        口述备忘（voice.memo）带 transcript：Mac 上转出的全文 text（一段一行）和 segments（每段的 start、end 秒，从开始录算起，
        和 text）；names：文字里读音和用户词典里的名字一样的地方 [{heard 原文的写法, name 词典的写法}]，原文没改，
        是不是指那个人要看上下文；transcribed_at 为空是还没转完，error 有值是没转成；transcript 为空是这一版没有录音或者删了。
        替用户办过的事（来源 mac:errand）带 errand：那一件的标题和整篇。"""
        return get(f"/v1/records/{seq}")

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def screen_timeline(start: Annotated[str, Field(description=TIME)], end: Time = None) -> str:
        """某段时间里屏幕上依次是什么：用户问“我刚才 / 某段时间在电脑上看了什么、干了什么”时用。
        按片段给：一段是同一块屏上连续在同一个 App、同一个窗口（和同一个网址）里的几帧，最长到整 10 分钟
        （一直开着同一个窗口时每 10 分钟一段）。每段给开始和结束时间、App、窗口、网址、帧数，
        这些帧的 seq（seqs，250-270 表示 250 到 270 每一个），
        和模型看截图写的描述：what（一句话：在干什么）、details（几条细节）。
        描述在片段结束、截图压进视频后才写（通常晚 10 分钟到 2 小时）；还没写的 what 为 null。
        这里没有屏幕上的字：要看原文，用 get_record 看那段里的帧。
        结果太长时只给前面的段，结果里有 more，照它说的接着查。"""
        data = json.loads(get("/v1/segments", order="asc", limit=SEGMENTS + 1, **{"from": start, "to": end}))
        segs = [{"start": s["t_start"], "end": s["t_end"], "app": s["app"], "window": s["window"], "url": s["url"],
                 "frames": len(s["frames"]), "seqs": spans(s["frames"]),
                 "what": s["description"] and s["description"]["what"],
                 "details": s["description"] and s["description"]["details"]} for s in data["segments"]]
        return _fit(segs, {"freshness": data["freshness"]}, "segments", "start", SEGMENTS)

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def screen_summaries(
        start: Annotated[str, Field(description=TIME)],
        end: Time = None,
        level: Annotated[str | None, Field(description="hour（每小时）或 day（每天）；不填两种都给")] = None,
    ) -> str:
        """每小时、每天的总结：用户问“我今天、昨天、某个下午都干了什么、做成了什么”时先用这个，再用 screen_timeline 看细节。
        给和 start 到 end 有重叠的总结，按时间先后。每条有 level（hour / day）、time（用户本地时间，如 2026-12-08 20:00–21:00）、
        start、end（UTC）和 summary（几句话）。
        小时另有 blocks（这一小时分成的几块，“20:14–20:30 标题”）和 entities（专有名词）；
        天另有 done（有结果的事）、open（没做完的事）、timeline（一天分成的几大块）、apps（各 App 用了几分钟）。
        blocks、timeline 里的时间是用户的本地时间。小时过完、里面各段都描述完才写（通常晚 10 分钟到 2 小时），天过完才写一天的。"""
        data = json.loads(get("/v1/summaries", order="asc", limit=SUMMARIES + 1, level=level,
                              **{"from": start, "to": end}))
        items = []
        for s in data["summaries"]:
            x = {"level": s["level"], "time": s["label"], "start": s["t_start"], "end": s["t_end"],
                 "summary": s["summary"]}
            if s["level"] == "hour":
                x.update(blocks=_blocks(s["blocks"]), entities=s["entities"])
            else:
                x.update(done=s["done"], open=s["open"], timeline=_blocks(s["timeline"]),
                         apps="、".join(f"{a['app']} {round(a['minutes'])} 分钟" for a in s["apps"] if a["minutes"] >= 1))
            items.append(x)
        return _fit(items, {"freshness": data["freshness"]}, "summaries", "start", SUMMARIES)

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def about_me(q: Annotated[str | None, Field(description="只要含这些词的（空格分开，有一个就算）；不填给全部")] = None) -> str:
        """秘书记住的关于用户自己的事（docs/关于我.md 里在用的那些）：家人朋友叫什么、住在哪、生日、证件号、过敏……
        每条有 id（文件里行尾的编号）、line（一句）、section（分在哪一节）、origin（你说的 / 你亲手改的 / 你亲手写的 / 学来的）、
        values_filled（要换代号的值填好了没有）。用户问自己的情况、要填表、要用到家人的名字时先查这个。"""
        return get("/v1/memory/facts", q=q)

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def my_habits() -> str:
        """用户要秘书照着办的习惯（docs/我的习惯.md 里在用的那些，全部）：比如邮件都用英文回、没说几点的提醒都定在早上 8 点。
        每条有 id、line、origin、values_filled、rule（程序照它定的那一样，如“以后没说几点的提醒定在 8:00”；没有是 null）。
        替用户办事、写东西之前看一眼，照着办。"""
        return get("/v1/memory/habits")

    return server


def main() -> None:
    http = httpx.Client(base_url=os.environ["LOCAL_HELPER_URL"], timeout=60, trust_env=False,      # 直连，不走系统的代理
                        headers={"Authorization": f"Bearer {os.environ['LOCAL_HELPER_READ_TOKEN']}"})
    server = build(http)              # 它把日志级别开到 INFO
    logging.getLogger("httpx").setLevel(logging.WARNING)     # 不然每次查都把整条网址写到标准错误，里面有检索的词
    server.run()


if __name__ == "__main__":
    main()
