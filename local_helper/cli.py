"""命令行。

  local-helper migrate                      建表 / 升级表结构
  local-helper pair-code [--scopes write]   生成一次性配对码（给 iPhone App 用）
  local-helper token --name 名字 --scopes read   直接发一个令牌（给服务器上的采集器、秘书用）
  local-helper project [--watch]            运行投影器（--watch 常驻；看图描述这类后台活只在常驻时跑）
  local-helper replay 名字                  让某个投影器清空并从头重放
  local-helper retry 名字                   看图描述、总结、口述备忘的文字、扫名字里没做成的重做一遍
                                            （screen_descriptions | screen_summaries | voice_transcripts | name_scan）
  local-helper status                       每个来源新到什么时候、各存储追到哪儿了
  local-helper model                        本地模型：服务上有哪几个、能做什么、加载着哪个，在用哪个（docs/模型接口.md）
  local-helper model use 型号               换型号：什么活都用它。常驻服务不用重启；开着 ./ask、./do 的时候不换
  local-helper embed-check                  试一下配好的向量模型：通不通、几维、准不准、多快
  local-helper permission …                 每个来源准做什么、准给谁：list、allow、deny、revoke（docs/authorization.md）
  local-helper confirm 来源 流 哪一样 编号   采集器停下来问的那一件，本人确认一次（docs/collector-contract.md 第 3 节）
  local-helper destination …                本机、局域网的一个地址背后是哪里：list、declare（docs/authorization.md）
  local-helper revoke 设备编号              吊销一台设备（采集端或秘书 App）：令牌、推送令牌作废，入口断开它的连接
  local-helper ask [-c 对话] 问题           问秘书一句（走本机接口 /v1/gateway/ask，回答边生成边打出来）
  local-helper preview [-c 对话] 问题       只看不发：走到发出前，打出将要发给云端的全文、认出的他本人的私事和这一轮发不发；
                                          不发、不留底
  local-helper turns [-c 对话]              看秘书网关的留底：每一轮发给云端的全文、拦下的、回答
  local-helper secretary …                  秘书 App 的入口：pair、devices、revoke、reset-keys、push-test、remind、consent（docs/秘书后台.md）
  local-helper backup …                     受保护备份与校验：create、verify、inspect、recover（docs/backup-inventory.md；须显式指定目的地）
  local-helper rehearse …                   恢复演练：把一份备份恢复到空目录、空库里核对，结果一直隔离（须显式指定目标，local_helper/rehearsal.py）
  local-helper retention --device 设备编号   留着这些占多少、只留某天以后的会少掉什么：只看不改，只说这台设备看得到的（docs/retention.md）
  local-helper erase …                      彻底删除一段时间、一个 App、一个对话、秘书记住的一条、办的一件事；只删图的规则（docs/删除.md）。默认只预演
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx

from dotenv import dotenv_values

from . import auth, authorization, embedcheck, erase, gateway, ingest, models, query
from .blobstore import BlobStore
from .client import lines
from .config import ROOT, Settings, home
from .db import make_pool, migrate, unapplied
from .embedder import make_embedder
from .projections import Ctx, name_scan, request_replay, run_all, watch
from .projections.registry import REGISTRY
from .projections.voice import VoiceWorker
from .projections.worker import Worker
from .vision import ModelUnavailable, Vision, make_vision

STAGES = {"search": "查资料", "pseudonymize": "换代号", "cloud": "云端回答", "local": "只在本机答"}


def ask(http: httpx.Client, text: str, conversation: str | None, outgoing: bool = False,
        out=sys.stdout, err=sys.stderr) -> int:
    """问秘书一句：阶段打到 stderr，回答边收边打到 stdout。http：base_url 指向接口、带着 chat 令牌。返回 0 是答完了（收到 done）；
    出错、没等到 done 就断了：说出来，返回 1，打出来的那半截不算回答。"""
    body = {"text": text, **({"conversation": conversation} if conversation else {})}
    try:
        return _ask(http, body, outgoing, out, err)
    except httpx.HTTPError as e:
        print(f"\n没答完：接口断了（{type(e).__name__} {e}）。上面打出来的不是完整的回答", file=err)
        return 1


def _ask(http: httpx.Client, body: dict, outgoing: bool, out, err) -> int:
    with http.stream("POST", "/v1/gateway/ask", json=body) as r:
        if r.status_code != 200:
            print(f"出错（HTTP {r.status_code}）：{r.read().decode()}", file=err)
            return 1
        said = ""
        for line in lines(r):
            ev = json.loads(line)
            if ev["type"] == "stage":
                print(f"（{STAGES[ev['stage']]}…）", file=err, flush=True)
            elif ev["type"] == "delta":
                said += ev["text"]
                print(ev["text"], end="", file=out, flush=True)
            elif ev["type"] == "error":
                at = f"对话 {ev['conversation']} 第 {ev['turn']} 轮" if ev["turn"] else "还没开始答，没有留底"
                print(f"\n出错（{ev['error']}）：{ev['detail']}（{at}）", file=err)
                return 1
            else:
                print(file=out)
                if ev["answer"] != said:              # 本机答的：日期和星期、谁几点说的，写完才照资料改对（Gateway.here）
                    print(f"\n照资料改对的全文：\n{ev['answer']}", file=out)
                if outgoing:
                    print(json.dumps(ev["outgoing"], ensure_ascii=False, indent=2), file=err)
                if ev["caught"]:
                    print(f"（最后一查拦下 {len(ev['caught'])} 处）", file=err)
                if ev["answered_by"] == "local":
                    why = f"{gateway.sensitive.STAY[ev['stay']]}：没发云端，在本机答的" if ev["stay"] else f"{ev['refused']}：没发云端，在本机答的" if ev["refused"] \
                        else gateway.sensitive_line(ev["sensitive"])
                    print(f"（{why}）", file=err)
                print(f"（对话 {ev['conversation']} 第 {ev['turn']} 轮；接着问：local-helper ask -c {ev['conversation']} …）",
                      file=err)
                return 0
    print("\n没答完：没等到收尾就断了。上面打出来的不是完整的回答", file=err)
    return 1


def model(args: argparse.Namespace, v: Vision) -> int:
    """local-helper model …：看、换在用的型号；给 Qwen Code 写设置。服务上没有的、不能看图的（看图描述用不了）不换。"""
    try:
        if args.do == "settings":
            if args.hold is not None:                                  # 先占着再看在用哪个：看完了、还没开起来的时候也换不了
                fcntl.flock(args.hold, fcntl.LOCK_SH)
            m = v.spec
            if args.hold is not None:
                models.hold(args.hold, m.name)
            d = models.qwen_code(m, v.url, args.key)
            models.put(args.file, models.for_ask(d, json.loads(args.ask.read_text("utf-8"))["mcpServers"]) if args.ask else d)
            print(m.name)
            return 0
        have = v.models()
    except ModelUnavailable as e:
        print(e, file=sys.stderr)
        if args.do is None and v.model:
            print(f"在用的：{v.model}")
        return 1
    if args.do == "use":
        if args.name not in have:
            print(f"服务上没有 {args.name}，没换。有的是：{'、'.join(have)}", file=sys.stderr)
            return 1
        if have[args.name].images is False:
            print(f"{args.name} 不能看图，看图描述用不了它，没换", file=sys.stderr)
            return 1
        with models.windows(v.choice.path) as opened:
            if opened is not None and args.name != (now := v.model or opened):        # 选的那个文件读不懂了，照窗口自己写的认
                print(f"还有开着的 ./ask 或 ./do，用的是 {now or '哪个不知道'}，没换：它们从头到尾用一个型号，换了就是两个型号来回挤。先在那几个窗口里 /quit，再换", file=sys.stderr)
                return 1
            v.choice.use(args.name)
        print("换好了，下一个请求就用它。")
    state = {"loaded": "加载着", "loading": "正在加载", "unloaded": "没加载"}
    print(f"{v.url} 上的型号：")
    for m in have.values():
        think = f"思考 {'、'.join(m.efforts)}{'' if 'none' in m.efforts else '（关不掉）'}" if m.efforts else "没说能调思考"
        print(f"  {m.name:<20} {state.get(m.state, '没说加载着没有')}  上下文 {f'{m.context:,}' if m.context else '没说'}  { {True: '能看图', False: '不能看图'}.get(m.images, '没说能不能看图')}  {think}")
    try:
        name = v.active()
    except ModelUnavailable as e:
        print(e, file=sys.stderr)
        return 1
    if name not in have:
        print(f"在用的：{name}。服务上没有它，什么都答不了：用 local-helper model use 型号 换一个")
        return 1
    print(f"在用的：{name}")
    if other := [m.name for m in have.values() if m.name != name and m.state in ("loaded", "loading")]:
        print(f"加载着的不是它，是 {'、'.join(other)}（刚换过，或者别的程序换上的）：下一个请求会换过来，要等一两分钟。")
    return 0


def permission(args: argparse.Namespace, conn, s: Settings) -> int:
    """local-helper permission …, destination …: record or show the user's decisions (authorization.py). Nothing else in this project records them.
    A recovery rehearsal only refuses everything, in its scratch database (rehearsal.py)."""
    if args.cmd == "destination" and args.do == "declare":
        print(f"{authorization.declare(conn, args.address, args.destination)} is {args.destination}")
    elif args.cmd == "permission" and args.do != "list":
        party = args.party or (authorization.HERE if args.activity in (authorization.COLLECT, authorization.RETAIN) else None)
        if party is None:
            raise ValueError(f"{args.activity} needs a party: a destination for analyze and disclose, a device_id or * for access")
        until = getattr(args, "until", None)
        if until and until.tzinfo is None:
            until = until.astimezone()
        authorization.decide(conn, args.source, args.activity, party, args.do, until)
        print(f"{args.do} {args.source} {args.activity} {party}" + (f" until {until.isoformat()}" if until else ""))
    rules = authorization.load(conn)
    if args.do == "list":
        if args.cmd == "permission":
            for (source, activity, party), (effect, expires) in sorted(rules.decisions.items()):
                state = "expired" if expires is not None and expires <= rules.at else effect
                print(f"{source}\t{activity}\t{party}\t{state}" + (f"\t{expires.isoformat()}" if expires else ""))
        else:
            for at, destination in sorted(rules.endpoints.items()):
                print(f"{at}\t{destination}")
        for name, url in (("local model", s.vision_url), ("embeddings", s.embed_url), ("cloud", s.cloud_url if s.sends_out else None)):
            if url:
                print(f"in use: {name}, {authorization.endpoint(url)}, {rules.destination(url)}")
    return 0


def _brief(t: dict) -> dict:
    """留底的一轮，只留要看的：发出去的这一条（历史在前几轮里）、拦下的、回答、用时。2026-12-23 以前补写的中断轮次没有
    took_ms、models；没有要发的消息时 outgoing 没有、是空的。"""
    sent = next((m["content"] for m in reversed((t.get("outgoing") or {}).get("messages") or [])), None)
    return {k: v for k, v in {
        "t_event": t["t_event"], "seq": t["seq"], "conversation": t["conversation"], "turn": t["turn"],
        "status": t["status"], "error": t["error"], "error_code": t.get("error_code"), "cloud_called": t.get("cloud_called"),
        "question": t["question"], "sent": sent,
        "removed": t.get("removed"), "caught": t.get("caught"), "answer": t.get("answer"),
        "unknown_codes": t.get("unknown_codes"), "took_ms": t.get("took_ms"), "models": t.get("models")}.items() if v is not None}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["secretary"]:                 # 自己的一套子命令和帮助：local-helper secretary -h
        from .secretary import cli as secretary_cli
        return secretary_cli.main(argv[1:])
    if argv[:1] == ["backup"]:                    # 受保护备份与校验：local-helper backup -h
        from . import backup as backup_cli
        return backup_cli.cli_main(argv[1:], volume_probe=backup_cli.host_volume_probe())
    if argv[:1] == ["rehearse"]:                  # 离线恢复演练：local-helper rehearse -h
        from . import backup, rehearsal
        return rehearsal.cli_main(argv[1:], volume_probe=backup.host_volume_probe())
    ap = argparse.ArgumentParser(prog="local-helper", description="个人数据记录系统")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("pair-code")
    p.add_argument("--scopes", default="write")
    p.add_argument("--ttl", type=int, default=15, help="有效分钟数")
    p = sub.add_parser("token")
    p.add_argument("--name", required=True)
    p.add_argument("--platform", default="server")
    p.add_argument("--scopes", default="write")
    p = sub.add_parser("project")
    p.add_argument("--watch", action="store_true")
    p = sub.add_parser("replay")
    p.add_argument("name", choices=[x.name for x in REGISTRY])
    p = sub.add_parser("retry", help="看图描述、总结、口述备忘的文字、扫名字里没做成的重做一遍（要调模型）")
    p.add_argument("name", choices=["screen_descriptions", "screen_summaries", "voice_transcripts", "name_scan"])
    sub.add_parser("status")
    p = sub.add_parser("model", help="本地模型：有哪几个、能做什么，在用哪个（docs/模型接口.md）")
    ms = p.add_subparsers(dest="do")
    q = ms.add_parser("use", help="换型号")
    q.add_argument("name", help="服务上的型号")
    q = ms.add_parser("settings", help="写一份给 Qwen Code 的设置，打出型号（./ask、./do 用）")
    q.add_argument("file", type=Path)
    q.add_argument("--ask", type=Path, metavar="qwen-mcp.json", help="./ask 的：带着哪些工具服务，另写上只有查资料的不用问")
    q.add_argument("--hold", type=int, metavar="9", help="脚本开着 data/model-choice.open 的那个描述符：占着它，窗口关掉以前换不了型号（models.windows）")
    p = sub.add_parser("embed-check")
    p.add_argument("--samples", type=int, default=64, help="测速度用多少段文字")
    p = sub.add_parser("permission", help="what each source may be used for (docs/authorization.md)")
    ps = p.add_subparsers(dest="do", required=True)
    ps.add_parser("list", help="the decisions in force, and where the configured models are")
    for effect, what in ((authorization.ALLOW, "approve"), (authorization.DENY, "refuse, over any approval"), (authorization.REVOKE, "withdraw an approval or a refusal")):
        q = ps.add_parser(effect, help=what)
        q.add_argument("source", help="a source_id, or * for every source")
        q.add_argument("activity", choices=authorization.ACTIVITIES)
        q.add_argument("party", nargs="?", help="analyze, disclose: this-machine, lan:<name> or external:<host>. access: a device_id, or *. Not needed for collect and retain")
        if effect == authorization.ALLOW:
            q.add_argument("--until", type=datetime.fromisoformat, help="when the approval ends, e.g. 2027-01-31T18:00; local time without a zone")
    p = sub.add_parser("destination", help="what is behind an address on this machine or the local network (docs/authorization.md)")
    ds = p.add_subparsers(dest="do", required=True)
    ds.add_parser("list")
    q = ds.add_parser("declare")
    q.add_argument("address", help="the address as configured, e.g. http://127.0.0.1:8080")
    q.add_argument("destination", help="where data sent there ends up: this-machine, lan:<name> or external:<host>")
    p = sub.add_parser("confirm", help="采集器停下来问的那一件，本人确认一次：照它说的那一行原样写（docs/collector-contract.md 第 3 节）")
    p.add_argument("source", help="来源编号")
    p.add_argument("stream", help="哪一条流")
    p.add_argument("claim", choices=ingest.CLAIMS, help="new-source 是另一个来源，不是改了名；new-stream 从头收这一条；device 同一个账户、这条流由这台设备（这个令牌）来写，别的先停；"
                                                        "account 同一个账户、上游换了编号；library 以前用过的库又回来了。同一样只有最后一次的算数")
    p.add_argument("code", help="编号：事实变了就不算数")
    p.add_argument("--outside", action="append", default=[], metavar="来源", help="new-source：这个来源上的删除和不准管不到新的来源，知道。有几个写几次")
    p = sub.add_parser("revoke")
    p.add_argument("device_id")
    p = sub.add_parser("ask")
    p.add_argument("text", nargs="+")
    p.add_argument("-c", "--conversation", help="接着这个对话问；不给就开一个新对话")
    p.add_argument("--outgoing", action="store_true", help="最后把这一轮发给云端的全文也打出来")
    p = sub.add_parser("preview")
    p.add_argument("text", nargs="+")
    p.add_argument("-c", "--conversation", help="接着这个对话问时会发什么；不给就当新对话")
    p = sub.add_parser("turns")
    p.add_argument("-c", "--conversation")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--full", action="store_true", help="每一轮的全部字段（含外发全文、代号对照、给本地模型的资料）")
    sub.add_parser("secretary", help="秘书 App 的入口：local-helper secretary -h")
    sub.add_parser("backup", help="受保护备份与校验：local-helper backup -h（须显式指定目的地）")
    sub.add_parser("rehearse", help="离线恢复演练：local-helper rehearse -h（须显式指定空目录和空库）")
    p = sub.add_parser("retention", help="what keeping the archive costs, and what a shorter retention would leave out. Changes nothing (docs/retention.md)")
    p.add_argument("--device", required=True, help="tell only what this device_id may read")
    p.add_argument("--source", help="only this source_id")
    p.add_argument("--kind", action="append", help="only this kind. Can be repeated")
    p.add_argument("--from", dest="t_from", help="event time, included, e.g. 2026-12-08T14:00; local time without a zone")
    p.add_argument("--to", dest="t_to", help="event time, excluded")
    p.add_argument("--keep-since", action="append", default=[], metavar="TIME", help="a scenario: what only older items use. Can be repeated")
    p = sub.add_parser("erase", help="彻底删除、只删图（docs/删除.md）；不加 --execute 只预演")
    es = p.add_subparsers(dest="what", required=True)
    q = es.add_parser("range", help="删一段时间（可以再限定来源、App）")
    q.add_argument("--from", dest="t_from", required=True, help="开始（含），如 2026-12-08T14:00；不写时区按本地时间")
    q.add_argument("--to", dest="t_to", required=True, help="结束（不含）")
    q.add_argument("--source", help="只删这个来源的，如 mac:screen")
    q.add_argument("--app", help="只删这个 App 的屏幕记录（帧、界面元素、界面事件、解析出的消息）")
    q = es.add_parser("conversation", help="删一个对话：屏幕上的（--app 和 --title），或秘书的（--id）")
    q.add_argument("--app")
    q.add_argument("--title", help="对话的标题（聊天窗口的标题）")
    q.add_argument("--id", help="秘书的对话编号：整个对话一起删，不能和别的条件一起给")
    q.add_argument("--from", dest="t_from")
    q.add_argument("--to", dest="t_to")
    es.add_parser("rules", help="只删图的规则（docs/删除规则.md）现在就跑一遍")
    q = es.add_parser("memory", help="彻底删秘书记住的一条（关于我.md、我的习惯.md 行尾的编号，如 f12）")
    q.add_argument("id", help="编号，如 f12、h3")
    q = es.add_parser("errand", help="删办的一件事（./do）：他说的话、每一步、由它写出来的")
    q.add_argument("id", help="编号，如 2026-12-20-153012（App 里那件事的页面上有）")
    for name, q in es.choices.items():
        q.add_argument("--execute", action="store_true", help="真删（不加只预演，什么都不改）")
        if name not in ("rules", "memory"):
            q.add_argument("--turns", action="store_true", help="引用过被删内容的秘书问答也一并删")
    args = ap.parse_args(argv)
    if args.cmd == "erase" and args.what == "conversation" and not (args.id or (args.app and args.title)):
        ap.error("erase conversation：要么给 --id（秘书的对话），要么给 --app 和 --title（屏幕上的对话）")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 不然每次调用向量模型都记一行
    s = Settings.from_env()

    if args.cmd == "migrate":
        applied = migrate(s.dsn)
        print("已执行：" + (", ".join(f"{v:03d}" for v in applied) if applied else "无（已是最新）"))
        return 0

    if args.cmd == "model":                       # 不用先读进 .env。两处都有的照 .env，和常驻服务一样（dotenv run）
        env = {**os.environ, **dotenv_values(ROOT / ".env")}
        s = Settings.from_env(env)
        if (v := make_vision(s)) is None:
            print("没配本地模型：在 .env 里设 LOCAL_HELPER_VISION_URL 和 LOCAL_HELPER_VISION_MODEL", file=sys.stderr)
            return 1
        if args.do == "use" and home() != ROOT and not env.get("LOCAL_HELPER_MODEL_CHOICE"):
            print(f"这里是 worktree，用的是主目录在用的那一个，没换。要换到 {home()} 里换", file=sys.stderr)
            return 1
        args.key = s.vision_key
        return model(args, v)

    if args.cmd == "ask":
        # 不限时：排队、换型号等多久都等；接口没了，连接自己会断
        http = httpx.Client(base_url=os.environ["LOCAL_HELPER_URL"], timeout=httpx.Timeout(None, connect=5.0), trust_env=False,
                            headers={"Authorization": f"Bearer {os.environ['LOCAL_HELPER_CHAT_TOKEN']}"})
        return ask(http, " ".join(args.text), args.conversation, args.outgoing)

    if args.cmd == "embed-check":
        return embedcheck.run(make_embedder(s), samples=args.samples, total_chars=embedcheck.text_in_store(s.dsn))

    pool = make_pool(s.dsn, max_size=4)
    try:
        if args.cmd == "pair-code":
            with pool.connection() as conn:
                code, expires = auth.create_pair_code(conn, args.scopes.split(","), args.ttl)
            print(f"配对码：{code}\n有效期至：{expires.isoformat()}")
        elif args.cmd == "token":
            with pool.connection() as conn, conn.transaction():
                device_id = auth.create_device(conn, args.name, args.platform)
                token = auth.create_token(conn, device_id, args.scopes.split(","))
            print(f"设备编号：{device_id}\n令牌（只显示这一次）：{token}")
        elif args.cmd == "project" and (left := unapplied(s.dsn)):       # 投影器照升过级的表算：没升级就开始，会把写好的描述、总结清掉重做
            print(f"建表脚本没升级（{', '.join(f'{x:03d}' for x in left)}）：先 local-helper migrate", file=sys.stderr)
            return 1
        elif args.cmd == "project":
            ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir),
                      erase_rules=Path(s.erase_rules), errands=Path(s.errand_dir), models=Path(s.models_dir),
                      dictionary=Path(s.dictionary), sends_out=s.sends_out, screenpipe=erase.screenpipe_client(s))
            if args.watch:
                watch(pool, ctx, s.dsn)
            else:
                print(json.dumps(run_all(pool, ctx), ensure_ascii=False))
        elif args.cmd == "replay":
            with pool.connection() as conn:
                request_replay(conn, args.name)
            print(f"{args.name} 将在投影器下次运行时清空并从头重放")
        elif args.cmd == "retry" and args.name == "name_scan":
            with pool.connection() as conn:
                print(f"name_scan：{name_scan.again(conn)} 行放回去了，后台接着扫")
        elif args.cmd == "retry":
            ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir),
                      models=Path(s.models_dir), dictionary=Path(s.dictionary))
            if args.name == "voice_transcripts":
                out = VoiceWorker(pool, ctx, next(p for p in REGISTRY if p.name == args.name)).retry()
            else:
                out = Worker(pool, ctx, next(p for p in REGISTRY if p.name == "screen_descriptions")).retry(args.name)
            print(f"{args.name}：重做 {out['retried']} 条，做成 {out['done']} 条，还是不行 {out['failed']} 条"
                  + (f"；过时的错删掉 {out['stale']} 行" if "stale" in out else "")
                  + (f"；没获准给模型、没做的 {out['refused']} 条（local-helper permission list）" if "refused" in out else ""))
        elif args.cmd == "status":
            ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir), sends_out=s.sends_out)
            with pool.connection() as conn:
                out = query.status(conn, s.stale_hours, REGISTRY, ctx)
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        elif args.cmd in ("permission", "destination"):
            with pool.connection() as conn:
                return permission(args, conn, s)
        elif args.cmd == "confirm":
            with pool.connection() as conn:
                ingest.confirm(conn, args.source, args.stream, args.claim, args.code, args.outside)
            print(f"确认了：{args.source} {args.stream} {args.claim}。采集器下一次跑的时候用，只管这一次")
        elif args.cmd == "revoke":
            with pool.connection() as conn:
                print(auth.revoke_device(conn, args.device_id))
        elif args.cmd == "turns":
            with pool.connection() as conn:
                out = gateway.list_turns(conn, conversation=args.conversation, limit=args.limit)
            print(json.dumps(out if args.full else [_brief(t) for t in out], ensure_ascii=False, indent=2, default=str))
        elif args.cmd == "preview":
            ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), vision=make_vision(s), diary=Path(s.diary_dir))
            gw = gateway.Gateway(pool, ctx, None, s, "preview", preview=True)
            messages, sens = gw.preview(args.conversation, " ".join(args.text))
            for m in messages:
                print(f"──── {m['role']} ────\n{m['content']}\n")
            print(gateway.sensitive_line(sens))
        elif args.cmd == "retention":
            from . import retention
            print(retention.cli(args, s, pool))
        elif args.cmd == "erase":
            rep = erase.cli(args, s, pool)
            print(erase.text(rep))
            return 1 if rep.get("errors") else 0
    except auth.NoDevice as e:
        print(e, file=sys.stderr)
        return 1
    except ValueError as e:
        if args.cmd not in ("permission", "destination", "confirm", "retention"):
            raise
        print(e, file=sys.stderr)
        return 1
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
