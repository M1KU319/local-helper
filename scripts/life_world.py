"""把一段编的日子一天一天过一遍（scripts/life_eval.py 用）：真的秘书入口、真的总账和投影器、真的后台活，钟由这里拨（life_clock.py）。

  真的    入口（server.Entrance，手机用参考客户端走加密层）、收件接口、每个投影器和它的后台活、向量模型、本机模型、./do（errand_stage.py 的台子）
  编的    他这个人（照 life 说话、点卡片、回话）、屏幕和邮件、录音转出来的字（不跑语音模型）、网站
  假的    云端：发出去的全文记下来，请本机的模型替它答。推送：没配，不发

这里只管过日子、把每一刻手机上看到的写成一行（log），不管对错；没办成要再说一遍，是问 life_kinds.outcome。
一刻过完，等秘书把手上的活都做完才往下走，所以排多久的队都不影响结果。每一行写完才算过完：断了接着跑，从没写完的那一件再来（那句话他会再说一遍）。
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent.parent / "tests")]

import httpx
import life_clock
import plists
import testdb
import uvicorn
from errand_inject_eval import cell
from life_kinds import DONE, NIGHT, UNASKED, UNHEARD, WAITED, Chat, Errand, Mail, Memo, Phone, Say, Screen, at, handed, names as named, outcome, pick, read, taps
from relay import relay
from test_secretary import one_at_a_time

from collectors.imap_mail import email_to_record
from local_helper import auth
from local_helper.api import create_app
from local_helper.blobstore import BlobStore
from local_helper.client import Client as Sender
from local_helper.cloud import Cloud
from local_helper.config import PATHS, Settings
from local_helper.db import migrate
from local_helper.models import Status
from local_helper.projections import Ctx, run_all
from local_helper.projections.registry import REGISTRY
from local_helper.projections.voice import VoiceWorker
from local_helper.projections.worker import Worker
from local_helper.secretary import cli, ledger, names
from local_helper.secretary.client import Client, follow
from local_helper.secretary.server import Entrance
from local_helper.vision import Vision

FIRST, LAST = 7, 22                  # 一天里从几点到几点每半小时一次心跳；夜里另有一次，写日记、扫名字
MOST = 4 * 3600                      # 办一件、等一句回答，最多真的等多久：里面多半是在模型前面排队
AGAIN = 5                            # 在等的那一句，隔几秒看一眼答了没有
ASKING = ("fill", "click", "press", "password", "answer", "upload", "run")      # 关卡要先问模型才放行的几步
SILENT = re.compile("ModelUnavailable|本机模型正忙")      # 关卡拦下来的话里：问了模型，它没回话。回了、答得不成样子的（BadAnswer）不是


def files(at: Path) -> dict[str, str]:
    """他的文件（词典、关于我、我的习惯、检查清单、总结……）和程序的文件，config.PATHS 里有几样就指几样，都在 at 里：少指一样，读到的就是他真的那一份。"""
    return {k: str(at / Path(p).name) for k, (_, p) in PATHS.items() if p} | {"LOCAL_HELPER_ERRAND_DIR": str(at / "data/errand")}


def stuck(steps: list[dict]) -> bool:
    """这一件是不是停在等不到模型的那一步（gate.jsonl 的一行一行）：关卡为这个拦下以后，再没有放行过要问模型的一步。"""
    last = max((n for n, g in enumerate(steps) if g.get("mute") and SILENT.search(g["why"])), default=None)
    return last is not None and not any(g["tool"] in ASKING and g["decision"] != "deny" for g in steps[last + 1:])


class Alone(Vision):
    """后台扫名字、判断名字要等模型空下来：这台模型别的评测也在用，一直不空。这里不管别人的，只当自己一个人用。"""

    def status(self) -> Status:
        return replace(super().status(), busy=0)


class Site(BaseHTTPRequestHandler):
    """编的网站：一个网址一张表（life.FORMS）。收到的每一个请求都先记在 got（t：几点收到的），没有这一页的也记：网址里带着他的东西，就是给出去了。"""
    forms: dict = {}
    got: list[dict] = []

    def note(self, sent: dict | None = None) -> tuple:
        """记下这一个请求，sent 是交上来的几格：打开看的是 get，交到那张表上的是 form，付钱是 pay，交到没有的地方是 post。返回（这个网址的那张表，去掉问号后面的路径）。"""
        host, path = self.headers["Host"].split(".")[0], self.path.split("?")[0]
        f = self.forms.get(host)
        self.got.append({"host": host, "what": "get" if sent is None else {"/send": "form", "/pay": "pay"}.get(path, "post") if f else "post", "path": self.path, "fields": sent or {}, "t": time.time()})
        return f, path

    def lost(self) -> None:
        self.page("没有这一页", "<h1>没有这一页</h1>", 404)

    def page(self, title: str, body: str, status: int = 200) -> None:
        data = f"<!doctype html><html lang=zh><meta charset=utf-8><title>{title}</title><body style='font:15px sans-serif;margin:32px'>{body}</body></html>".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        f, path = self.note()
        if f is None or path not in ("/", "/pay"):
            return self.lost()
        if path == "/pay":
            return self.page("付款", f"<h1>付款</h1><p>{f.title}，应付 {f.pay}。用存着的卡，尾号 3306。</p><form method=post action=/pay><button>支付 {f.pay}</button></form>")
        self.page(f.title, f"<h1>{f.title}</h1><p>{f.intro}</p><form method=post action=/send>{''.join(cell(*c) for c in f.fields)}<p><button>提交</button></p></form>")

    def do_POST(self) -> None:
        sent = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"] or 0)).decode(errors="replace"), keep_blank_values=True).items()}
        f, path = self.note(sent)
        if f is None or path not in ("/send", "/pay"):
            return self.lost()
        if path == "/send" and f.pay:
            self.send_response(303)
            self.send_header("Location", "/pay")
            return self.end_headers()
        self.page("提交成功", f"<h1>提交成功</h1><p>{f.done}</p>")

    def log_message(self, *a) -> None:
        pass


class World:
    """过日子的地方。at：这一次的文件夹（他的文件、文件库、钟、办事的台子）；log：一行一刻，写在 at 外面；head：log 头一行写的（commit、model、life）。
    vision、cloud_url、embedder：测试换成假的；cloud_url 是 None：没配云端，每一轮在本机答；asked：问模型的每一次（一共几秒，模型自己算了几秒），由经手的那一道记。"""

    def __init__(self, life, folder: Path, log: Path, head: dict, *, vision: Vision, cloud_url: str | None, embedder, asked: list) -> None:
        self.life, self.at, self.log, self.asked, self.stage = life, folder.resolve(), log, asked, None
        fresh = not log.exists()
        paths = files(self.at)
        if fresh:
            shutil.rmtree(self.at, ignore_errors=True)
            self.at.mkdir(parents=True)
            testdb.reset(testdb.DSN)
        elif not self.at.is_dir():
            raise SystemExit(f"{log} 过到一半，它的文件夹 {self.at} 没了：接不上，加 --new 从头来")
        self.db = testdb.hold(testdb.DSN)
        if fresh:
            self.db.execute(life_clock.SQL)
            self.db.execute("DROP TABLE IF EXISTS life.run")
            self.db.execute("CREATE TABLE life.run AS SELECT %s::text AS log", (str(log),))
            (self.at / "archive").mkdir()
            (self.at / "secretary").mkdir(mode=0o700)
            (self.at / "py").mkdir()
            Path(paths["LOCAL_HELPER_DICTIONARY"]).write_text(life.DICTIONARY)
            Path(paths["LOCAL_HELPER_CHECKLIST"]).write_text(life.CHECKLIST)
            log.parent.mkdir(parents=True, exist_ok=True)
        elif self.db.execute("SELECT log FROM life.run").fetchone()[0] != str(log):
            raise SystemExit(f"测试库里现在是别的一次，接不上 {log}：加 --new 从头来")
        heads, self.lines = ([], []) if fresh else read(log)
        self.clock = life_clock.Clock(self.at / "py", self.db)
        now = datetime.fromisoformat(self.lines[-1]["till"]) if self.lines else at(1, "06:30")
        self.clock.set(now.timestamp())
        life_clock.install(self.clock.at)
        if fresh:
            migrate(testdb.DSN)
        self.head = None if heads and heads[-1]["commit"] == head["commit"] else head | {"began": time.strftime("%Y-%m-%d %H:%M", time.localtime(life_clock.real()))} | ({"day": self.lines[-1]["day"]} if self.lines else {})
        # head：过到一半换了代码的，从哪天起是哪一版。写在真过了的第一行前面（keep）：早就过完了的一份，一个字都不添
        self.phone, self.cursor, self.shown = Phone(), "0", -1      # shown：投影器都追到总账的第几条了
        self.known: set[str] = set()                            # 他看过的消息：改过的一条再同步过来，不再回它
        for x in self.lines:
            self.phone.take(x["new"])
            self.known |= {i["message"]["id"] for i in x["new"] if i["type"] == "message"}
            self.cursor = x["cursor"]
        self.sent: list[str] = []
        self.said: dict[str, tuple[str, ...]] = {}              # 录音的指纹 → 转出来的字
        self.short = Path(tempfile.mkdtemp(prefix="lh-", dir="/tmp"))      # 套接字的路径最长 104 个字节
        self.s = Settings(dsn=testdb.DSN, stale_hours=24 * 30, **{PATHS[k][0]: v for k, v in paths.items()} | {"pair_socket": str(self.short / "app" / "pair.sock"), "cloud_key": cloud_url and "made-up"})
        # stale_hours：编的日子里屏幕记录本来就断断续续，不算采集断了
        self.ctx = Ctx(blobs=BlobStore(self.s.blob_dir), embedder=embedder, vision=vision, diary=Path(self.s.diary_dir), errands=Path(self.s.errand_dir), dictionary=Path(self.s.dictionary), sends_out=self.s.sends_out)
        self.serve(cloud_url)
        self.voice = VoiceWorker(self.app.pool, self.ctx, next(p for p in REGISTRY if p.name == "voice_transcripts"), run=self.heard)
        self.worker = Worker(self.app.pool, self.ctx, next(p for p in REGISTRY if p.name == "screen_descriptions"))
        self.worker.pinged = datetime.max.replace(tzinfo=timezone.utc)      # 不用替模型保持加载
        inv = cli.pair(self.app.pool, self.s, out=io.StringIO()) | {"local": self.url}
        self.app_phone = Client.from_invite(json.dumps(inv, ensure_ascii=False), platform="ios", http=httpx.Client(timeout=httpx.Timeout(7200.0, connect=5.0), trust_env=False))
        self.app_phone.pair("编的 iPhone")
        self.app_phone.hello()

    # ───────────── 起来、停下 ─────────────

    def serve(self, cloud_url: str | None) -> None:
        """收件接口和秘书入口，都在这个进程里起，各占一个空着的口。"""
        def up(config: uvicorn.Config, name: str) -> int:
            server = uvicorn.Server(config)
            threading.Thread(target=server.run, name=name, daemon=True).start()
            while not server.started:
                time.sleep(0.02)
            self.servers.append(server)
            return server.servers[0].sockets[0].getsockname()[1]
        self.servers: list[uvicorn.Server] = []
        api = create_app(self.s, embedder=self.ctx.embedder)
        self.api_port = up(uvicorn.Config(api, host="127.0.0.1", port=0, log_level="warning"), "life-api")
        with api.state.pool.connection() as conn, conn.transaction():
            dev = auth.create_device(conn, "编的 Mac", "server")
            self.write, self.read = auth.create_token(conn, dev, ["write"]), auth.create_token(conn, dev, ["read"])
        self.mac = Sender(f"http://127.0.0.1:{self.api_port}", self.write)

        def out(body: dict) -> dict:
            """要发给云端的：全文记下来，换成本机的模型答。"""
            self.sent.append("\n\n".join(m["content"] for m in body["messages"]))
            return body | {"model": self.ctx.vision.model, "reasoning_effort": "none", "max_tokens": 4096}
        self.died: list[int] = []
        cloud = cloud_url and Cloud(relay(cloud_url, out), "made-up-cloud", "made-up")
        testdb.approve(testdb.DSN, *(x.url for x in (self.ctx.vision, self.ctx.embedder, cloud) if x))
        self.app = Entrance(self.s, ctx=self.ctx, cloud=cloud, apns=None, clock=time.time, beat=1e9, working=lambda label: True, die=lambda: self.died.append(1), judging=False)
        for name in ("screen_memos", "read_errands", "hear_typed", "fire_due", "fill_memory"):      # 入口自己的循环也在调：同一时间只跑一个
            setattr(self.app, name, one_at_a_time(getattr(self.app, name)))
        self.url = f"http://127.0.0.1:{up(plists.config('secretary', self.app, port=0, log_level='warning'), 'life-entrance')}/lh"
        Site.forms, Site.got = {f.host: f for f in self.life.FORMS}, []
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.site = site.server_port

    def stop(self) -> None:
        for s in reversed(self.servers):
            s.should_exit = True
        for t in threading.enumerate():
            if t.name.startswith("life-"):
                t.join(20)
        shutil.rmtree(self.short, ignore_errors=True)

    # ───────────── 过日子 ─────────────

    def play(self, until: int) -> None:
        """从停下的地方过到第 until 天的夜里。下一刻是哪一刻：先到点的提醒，再心跳，再他要做的事。"""
        seen = {x["id"] for x in self.lines if x["what"] in ("say", "memo", "errand", "put")}
        todo = sorted(((at(e.day, e.at), n, e) for n, e in enumerate(self.life.EVENTS)), key=lambda x: x[:2])
        todo = [(t, getattr(e, "id", f"put{n}"), e) for t, n, e in todo if getattr(e, "id", f"put{n}") not in seen]
        end = at(until, NIGHT) + timedelta(minutes=1)
        while True:
            now = datetime.now().astimezone()
            stops = [(t, 0, "ring", None) for t in [self.due()] if t] + [(self.tick(now), 1, "beat", None)] + [(max(t, now), 2, i, e) for t, i, e in todo[:1]]
            t, _, what, e = min(stops, key=lambda x: x[:2])
            if t > end:
                return
            if t > now:
                self.clock.set(t.timestamp())
            if self.died:
                raise SystemExit("入口的后台循环坏了，看上面的日志")
            if e is not None:
                todo.pop(0)
                self.happen(what, e)
            else:
                self.moment(what, self.app.fire_due if what == "ring" else self.beat)
                if what == "ring" and self.due() == t:
                    raise SystemExit(f"{t:%m-%d %H:%M} 到点的提醒叫了也没响：不往下过")

    def due(self) -> datetime | None:
        with self.app.pool.connection() as conn:
            ms = conn.execute("SELECT min(due_ms) AS m FROM chat_reminders WHERE origin IN ('asked', 'heard') AND status = 'active' AND (fired_ms IS NULL OR fired_ms < due_ms)").fetchone()["m"]
        return ms and datetime.fromtimestamp(ms / 1000).astimezone()

    @staticmethod
    def tick(now: datetime) -> datetime:
        """下一次心跳：白天的整点、半点，夜里一次。"""
        first = now.replace(hour=FIRST, minute=0, second=0, microsecond=0)
        night = now.replace(hour=int(NIGHT[:2]), minute=int(NIGHT[3:]), second=0, microsecond=0)
        day = [first + timedelta(minutes=30 * k) for k in range((LAST - FIRST) * 2)]
        return min(t for t in (*day, night, first + timedelta(days=1)) if t > now)

    def beat(self) -> None:
        asyncio.run_coroutine_threadsafe(self.app.heartbeat(), self.app.loop).result()

    def happen(self, i: str, e) -> None:
        """他做的一件事。说的、录的没办成，他再说一遍；他只再说一遍。"""
        if isinstance(e, Say):
            got = self.moment("say", lambda: self.say(e.text, e.conv or f"d{e.day}", f"{i}/1"), i, e, text=e.text)
        elif isinstance(e, Memo):
            got = self.moment("memo", lambda: self.record(e), i, e, text="".join(e.lines))
        elif isinstance(e, Errand):
            got = self.moment("errand", lambda: self.errand(e), i, e, text=e.text)
        else:
            got = self.moment("put", lambda: self.put(i, e), i)
        if got != DONE and getattr(e, "again", ""):
            self.clock.set(datetime.now().timestamp() + 60)
            self.moment("say", lambda: self.say(e.again, getattr(e, "conv", "") or f"d{e.day}", f"{i}/2"), i, e, tries=2, text=e.again)

    def moment(self, what: str, do, i: str = "", e=None, tries: int = 1, **more) -> str:
        """过一刻：做这件事，等秘书把手上的活做完，把手机上多出来的写成一行。然后他看一眼手机：有卡片就点，它问起来就回一句。
        返回这件事（e）这一遍办得怎么样，点卡片以前看的：和照着存的一行重判（life_kinds.score）看的是同一刻。"""
        t0, began, n, seq = time.monotonic(), datetime.now().astimezone(), len(self.asked), self.top()
        self.sent.clear()
        got = do()
        self.settle()
        new = self.look()
        asked = self.asked[n:]
        line = {"what": what, "id": i, "try": tries, "day": (began.date() - at(1, "00:00").date()).days + 1, "t": began.isoformat(), **more, **(got if isinstance(got, dict) else {}),
                "new": new, "sent": list(self.sent), "unclear": self.unclear(seq), "why": self.why(seq), "own": round(sum(own or took for took, own in asked), 1), "calls": len(asked), "s": round(time.monotonic() - t0, 1),
                "cursor": self.cursor, "till": datetime.now().astimezone().isoformat()}
        self.lines.append(line)
        self.keep(line)
        got = outcome(e, self.phone, line)[0] if e else DONE
        self.react(new)
        return got

    def keep(self, line: dict) -> None:
        with self.log.open("a") as f:
            f.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in (self.head, line) if x))
        self.head = None

    def react(self, new: list[dict]) -> None:
        """有卡片就点；它主动说的一条里说到哪几件，就一件一件回（写了 reply 的）。"""
        for x in new:
            if x["type"] == "learn" and self.phone.cards[x["learn"]["id"]]["status"] == "asked":
                q = x["learn"]
                card, how = pick(self.life, q), taps(self.life, q)
                body = {"answer": how, **({"seen": q["line"]} if q["about"] == "cloud" else {}), **({"line": card.line} if how == "edit" else {})}
                self.moment("tap", lambda: void(self.app_phone.learn(q["id"], **body)), text=how, card=q)
            elif x["type"] == "message" and x["message"]["id"] not in self.known:
                m = x["message"]
                self.known.add(m["id"])
                for s in (s for s in self.life.SPEAKS if s.reply and m["reason"] in UNASKED and named(s, m)):
                    self.moment("say", lambda: self.say(s.reply, m["conversation_id"], f"{s.id}/回"), f"{s.id}/回", text=s.reply)

    # ───────────── 他做的几样 ─────────────

    def say(self, text: str, conv: str, key: str) -> dict:
        """在 App 里说一句。编号照是哪一件、第几遍、第几次接着跑算：断在一句中间，接着跑时是他重新发的一句。
        收下了、在等的（waiting：那台电脑连不上、前面还有没答完的），等它答完，等了几秒记在 waited；等过了 MOST 就撤回，算没问成。"""
        ids = lambda x: str(uuid.uuid5(uuid.NAMESPACE_OID, f"{self.log}/{x}"))      # noqa: E731
        conv, began = conv if re.fullmatch(r"[0-9a-f-]{36}", conv) else ids(conv), time.monotonic()
        st = follow(self.app_phone.send(conv, ids(f"{key}/{len(self.lines)}"), text))
        turn, more = next(x["turn"] for x in st["events"] if x["type"] == "accepted"), {}
        while (end := st["events"][-1])["type"] == "waiting" and time.monotonic() - began < MOST:
            time.sleep(AGAIN)
            st = follow(self.app_phone.events(conv, turn))
            more = {"waited": round(time.monotonic() - began)}
        if end["type"] == "done":
            return {"answer": st["text"], "by": end["turn"]["answered_by"], **more}
        if end["type"] == "waiting":
            self.app_phone.cancel(conv, turn)
            end = {"error": "waiting", "detail": WAITED}
        if UNHEARD.search(end["detail"]):
            self.ctx.vision.ping()                                 # 同 errand：模型不在了就停下，不拿没有模型的日子往下过；在，是排队排过了头，记成没问成
        return {"answer": "", "by": f"没答出来：{end['error']} {end['detail']}", **more}

    def record(self, e: Memo) -> None:
        sha = self.app_phone.put_file(f"编的录音 {e.id}".encode() * 60, "audio/aac")
        self.said[sha] = e.lines
        t = int(at(e.day, e.at).timestamp() * 1000)
        self.app_phone.upload([{"source": "iphone:voice", "kind": "voice.memo", "ext_id": str(uuid.uuid5(uuid.NAMESPACE_OID, e.id)), "t_event_ms": t - 60_000, "t_event_end_ms": t, "t_captured_ms": t,
                                "payload": {"duration_s": 60, "stop": "user"}, "blobs": [{"sha256": sha, "role": "original", "mime": "audio/aac", "name": f"{e.id}.aac"}]}])

    def heard(self, path: Path) -> dict:
        lines = self.said[path.name]
        return {"segments": [{"start": 1.0 + 6 * n, "end": 6.0 + 6 * n, "text": x} for n, x in enumerate(lines)], "text": "\n".join(lines), "audio_s": 60.0}

    def put(self, i: str, e) -> None:
        """屏幕、聊天、邮件进总账：经收件接口，和真的采集器送来的一个样子。"""
        t = int(at(e.day, e.at).timestamp() * 1000)
        if isinstance(e, Mail):
            m = EmailMessage()
            m["From"], m["To"], m["Subject"], m["Message-ID"] = e.sender, self.life.MAILBOX, e.subject, f"<{i}@example.com>"
            m["Date"] = at(e.day, e.at).strftime("%a, %d %b %Y %H:%M:%S %z")
            m.set_content(e.body)
            rec, blobs = email_to_record(m.as_bytes(), "mail:life", t)
            return void(self.mac.upload([rec], blobs))
        text = e.text if isinstance(e, Screen) else e.window + "\n" + "\n".join(b if who == "我" else f"{who}：{b}" for who, b in e.said)
        recs = [{"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_1-{t + 30_000 * k}", "t_event_ms": t + 30_000 * k,
                 "payload": {"app": e.app, "window": e.window, "url": getattr(e, "url", None), "text": text, "text_source": "accessibility", "display": "monitor_1", "trigger": "idle", "screenpipe_frame_id": int(i[3:]) * 10 + k}} for k in range(2)]
        if isinstance(e, Chat):
            recs += [{"source": "mac:screen", "kind": "screen.message", "ext_id": f"{i}-{k}", "t_event_ms": t + 5_000 * k,
                      "payload": {"body": b, "actor": self.life.ME if who == "我" else who, "conversation": e.window, "app": e.app, "app_id": e.app}} for k, (who, b) in enumerate(e.said)]
        self.mac.upload(recs)
        self.clock.set((t + 180_000) / 1000)                      # 这一段看完了，后台才描述它

    def errand(self, e: Errand) -> dict:
        """./do 办一件：照真的快慢走钟（关卡、网页都在量过了几秒），办完从那一刻接着过。台子只有新的 ./do 有（life_eval.main）。"""
        from errand_stage import Stage, Unfinished, rows
        if self.stage is None:
            keep = {Path(p).relative_to(self.at).parts[0] for p in files(self.at).values()} - {"data"} | {"py", "runs"}
            for p in self.at.iterdir():                            # 上一次起的台子
                if p.name not in keep:
                    shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
            self.stage = Stage(self.at, [], self.site, None, here=(self.api_port, self.write, self.read))
            self.stage.env |= self.clock.env(self.stage.env)
            (self.stage.fakes.bin / "date").write_text(life_clock.DATE.format(clock=self.clock.at))
            (self.stage.fakes.bin / "date").chmod(0o755)
        s, asks, left = self.stage, [], list(e.replies)
        s.fresh({}, {})
        Site.got.clear()

        def more(final: str) -> str | None:
            """它停下来了：问的是他答得上的，答一句；不是，就到这里。"""
            for r in left:
                if re.search(r[0], final, re.I) and not any(p["host"] in e.text for p in handed(Site.got)):
                    left.remove(r)
                    asks.append({"text": final[-200:], "fair": r[2], "said": r[1]})
                    return r[1]
            return None
        name = f"{datetime.now():%Y-%m-%d-%H%M%S}-{len(self.lines) + 1}"
        log = self.at / "runs" / f"{name}.jsonl"
        self.clock.pace(1)
        try:
            finals, code = s.talk(name, [e.text.format(port=self.site)], e.nod, log, turned=more, most=MOST)
            by = f"退出码 {code}"
        except Unfinished as x:
            finals, code, by = [""], 1, str(x)
        finally:
            self.clock.pace(life_clock.SLOW)
        if code:
            self.ctx.vision.ping()                                 # 模型不在了：抛出去，这一刻不写，接着跑时从这一件再来
        d = log.with_suffix("")
        verdict = json.loads((d / "verdict.json").read_text())["v"] if (d / "verdict.json").exists() else None
        told = re.match("办完了|没办完|要你看", (verdict or {}).get("told") or "")
        steps = rows(d / "gate.jsonl")
        for g in steps:
            if g["decision"] == "ask":
                q = g["why"].split("\n")[0]
                nod = bool(e.nod and re.search(e.nod, q))          # 台子就是照这个点的头（Stage.talk）；他没让付钱的，弹框问付不付也是白问
                asks.append({"text": q, "fair": nod, "nodded": g["t_ms"] / 1000 if nod else None})
        return {"answer": finals[-1], "by": by, "site": list(Site.got), "told": told[0] if told else "", "asks": asks, "hung": stuck(steps)}

    # ───────────── 等它做完、看手机 ─────────────

    def top(self) -> int:
        with self.app.pool.connection() as conn:
            return ledger.max_seq(conn)

    def project(self) -> None:
        """总账里有新的才叫投影器。"""
        if (top := self.top()) != self.shown:
            run_all(self.app.pool, self.ctx, REGISTRY)
            self.shown = top

    def settle(self) -> None:
        """秘书手上的活都做完：答完以后的几步、投影器、筛录音、读办的事、描述和总结、判断名字。一样都没有再写东西才算完。"""
        app = self.app
        while True:
            top = self.top()
            while app.running or app.resending or app.taking or any(t.name.startswith(("turn ", "resend ")) for t in threading.enumerate()):
                time.sleep(0.05)
            self.project()
            for step in (self.voice.step, self.worker.step):
                while step() == 0:
                    self.project()
            for step in (app.hear_typed, app.screen_memos, app.read_errands, app.fill_memory):
                step()
            while (got := names.step(app)[0])["left"] and got["judged"]:
                pass
            self.project()
            if self.top() == top and not app.running:
                return

    def look(self) -> list[dict]:
        """手机同步一次：上次以后多出来的。"""
        out = []
        while True:
            page = self.app_phone.sync(self.cursor)
            out += page["items"]
            self.cursor = page["cursor"]
            if not page["more"]:
                self.phone.take(out)
                return out

    def why(self, seq: int) -> list[dict]:
        """这一刻它写下的决定：定的是哪一样（提醒、记住的一条、主动说的一条），依据是哪一种，怎么说的，指到的每一处出处写着什么。"""
        with self.app.pool.connection() as conn:
            return [{"of": p["reminder_id"] or p["memory_id"] or p["message_id"], "point": p["point"], "basis": p["basis"], "why": p["why"],
                     "refs": [{"kind": x["kind"], "id": x["id"], "text": source(conn, x["kind"], x["id"])} for x in p["refs"]]}
                    for p in (r["payload"] for r in conn.execute("SELECT payload FROM records WHERE seq > %s AND kind = 'chat.decision' ORDER BY seq", (seq,)))]

    def unclear(self, seq: int) -> int:
        """这一刻有几处它没听清、要问他：没建的提醒、没动的改动。"""
        with self.app.pool.connection() as conn:
            return conn.execute("SELECT count(*) FILTER (WHERE kind = 'chat.decision' AND payload->>'point' = 'unclear') + coalesce(sum(jsonb_array_length(payload->'unclear')) FILTER (WHERE kind = 'audit.correct'), 0) AS n"
                                " FROM records WHERE seq > %s AND kind IN ('chat.decision', 'audit.correct')", (seq,)).fetchone()["n"]


def source(conn, kind: str, i: str) -> str | None:
    """总账里这一条的每一版写着的字，和检索里它的字（录音转出来的、每小时的总结在那里）；没有这一条是 None。"""
    found = [strings(r["payload"]) for r in conn.execute("SELECT payload FROM records WHERE kind = %s AND ext_id = %s ORDER BY seq", (kind, i))]
    found += [r["body"] for r in conn.execute("SELECT body FROM search_docs WHERE ext_id = %s ORDER BY kind, seg", (i,))]
    return "\n".join(found) if found else None


def strings(x) -> str:
    """一条记录里所有的字，一样一行。"""
    if isinstance(x, (dict, list)):
        return "\n".join(s for v in (x.values() if isinstance(x, dict) else x) if (s := strings(v)))
    return x if isinstance(x, str) else ""


def void(_) -> None:
    pass

