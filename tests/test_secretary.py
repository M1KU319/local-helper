"""秘书 App 的入口（local_helper/secretary/）：真的 uvicorn（随机端口）、真的数据库、Python 参考客户端走真实的 HTTP。
本地模型、云端模型、APNs 都是测试里的假服务（httpx.MockTransport），不连任何真的模型和 Apple。"""

from __future__ import annotations
from privacy_decision import ORDINARY

import asyncio
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import plists
import pytest
import uvicorn
from basalt import status
import testdb
from conftest import DSN, VISION_MODEL, reply, serving, sse
from decision_fixture import Decisions
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from private import nothing

from local_helper import auth
from local_helper.cloud import Cloud
from local_helper.config import Settings
from local_helper.projections import Ctx
from local_helper.secretary import CONVERSATION, GATEWAY, INBOX, MESSAGE, PUSH_SENT, cli, ledger, pairing, server, told, wire
from local_helper.secretary.client import ApiError, Client, OuterError, follow
from local_helper.secretary.keys import Keys
from local_helper.secretary.push import Apns
from local_helper.secretary.server import ROUTES, Entrance, Listener, Reply
from local_helper.models import THINK_TOKENS
from local_helper.vision import Vision

CLOUD_MODEL, CLOUD_KEY = "gemini-4-carbon", "test-key-not-real"
TEAM, KEY_ID, TOPIC = "TEAM000000", "KEY0000000", "com.example.secretary"
VECTORS = Path(__file__).resolve().parent / "vectors"


# ───────────── 假服务 ─────────────

ASKED, INFERRED, FOLLOWUP, CHECK = ("你在帮一个人记下他要你到点提醒的事", "你在帮一个人留意以后该回头跟进的事",
                                    "你当时记下，到", "替他定时留意一件事")
MEMO = "从用户口述中提取"
CUT = object()                        # 假云端：流断在这里（没有结束标记，也没有 [DONE]）
DECIDE = object()                     # 通过实际传输的通用决策 schema 标记，和后台检索分开
REMEMBER, FILL = "你在帮一个人记住他亲口告诉你的", "亲手写进自己的"
JOTS = "他这次有没有叫助手把什么记下来"
WORTH = "他有没有告诉助手一件以后还用得上的事"
SAID = "一个人叫他的助手记下了几句话"
TOLD = "助手问了一个人几件事，他回了一句"
SWAP = "助手从里面写出了一句，要替他长期记着"
CHANGED = {"same": "是", "one": "是", "old": "不对了"}          # 换掉记着的一条以前问的：换
LASTING = "是只有这一次不一样，还是从此就变了"
ORDERS = "从他的话里还摘出了几条"
STANDING = "从里面找出说「以后怎么办」的"
SETTING = "助手有几样做法可以由他定"
ASIDE = "逐段看它和那句做法是什么关系"
CORRECT, LEARN = "你在帮一个人改你之前替他定的", "你在帮一个人的私人秘书学他的习惯"
WHICH = "看他问的是哪一件"
SAME = "你在帮一个人看新找出的跟进是不是他取消过的事"
SCAN = "马上要发给云端的大模型"
WORDS = "每一处都标了编号"             # 和平常的词同形的英文名：都说是平常的词（plain_words）
SUPPLEMENT = "核对独立附加答复"
SENSITIVE, LOCAL_ANSWER = "几类私事", "这一轮只在他自己的电脑上答"
HUSH, KIND = "有没有表示某件事不想让外面的公司、外面的模型或者别人知道", "他这句话说的是哪一种"      # sensitive.hush：先问有没有，说有的再问是不是只叫它别办
KEPT = "他说过不想让外人知道的几句话"               # 别往外说的一查（secretary/kept.py）
JUDGE, LOOK, KNOW, USE, LEVEL, NAME_SAID = (
    "一个名字是不是他的隐私", "你来挑错：它是外面公开的东西，还是他这边的东西", "只凭你本来就知道的答",
    "是一个平常说的词，也可能有人拿它当名字", "是哪一级的地方？", "他自己写了一句它是什么")


def all_told(prompt: str) -> dict:
    """他叫助手记的几句，问是不是说了一件事：都答是。"""
    return {n: "说事" for n in re.findall(r"^(\d+) ", prompt.split("<<<\n")[1].split("\n>>>")[0], re.M)}


def all_answered(prompt: str) -> dict:
    """问了他内容的几处，他说出来了没有：都答说了。"""
    return {n: "说了" for n in re.findall(r"^(\d+) ", prompt.split("每件前面是编号：\n")[1].split("\n他回的：")[0], re.M)}


def other_rules(prompt: str) -> dict:
    """这一轮说到了提醒、又摘出了习惯的，问它是不是就是那条提醒：都答另外的做法。"""
    return {n: "另外的做法" for n in re.findall(r"^(\d+)：", prompt.split("<<<\n")[3], re.M)}


def no_setting(prompt: str) -> dict:
    """他的话程序读不出、单独问在定哪一样的：都答不是。"""
    return {"what": "都不是", "about": None, "days": None, "value": None, "by": None, "rest": [], "why": [], "talk": []}


def lasted(prompt: str) -> dict:
    """说该换掉记着的一句的，问它是后来变了还是一开始就记错了：他说不对的是记错了，别的是变了。"""
    return {"how": "记错了" if "不对" in prompt.split("他后来说：\n<<<\n")[1].split("\n>>>")[0].splitlines()[-1] else "变了"}


def all_his(prompt: str) -> dict:
    """他叫助手以后照办的几处，是谁的意思、现在算不算：都答是他自己叫助手的、算数、以后都算。标了 * 的几段是一件事：说「要是」的是条件，说「除」的是例外。
    给它看的几条不许的：说的是可以了的，每一条都答不用守了；别的都照旧。"""
    cs = re.findall(r"^(\*?)(\d+) (.*)$", prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0], re.M)
    marked = [(int(n), c) for star, n, c in cs if star]
    on, but = [n for n, c in marked if "要是" in c or "如果" in c], [n for n, c in marked if "除" in c]
    what = [n for n, _ in marked if n not in on + but] or on
    said = "".join(c for n, c in marked if n in what)
    kind = "别做" if re.search("别|不要|不许|不", said) else "可以做了" if "可以" in said else "告诉他" if "告诉我" in said else "要做"
    return {"items": [{"what": what, "on": on, "but": but, "kind": kind, "who": "他叫助手的", "now": "算数", "long": "以后都算"}] if marked else [], "rest": [int(n) for star, n, _ in cs if not star],
            "bans": [{"no": int(n), **({"how": "不用守了", "by": what} if kind == "可以做了" else {"how": "还照旧", "by": []})} for n in re.findall(r"^第 (\d+) 条：", prompt, re.M)]}


def all_reasons(prompt: str) -> dict:
    """定几点、几条的一句旁边、说不相干的几段，单独问各是什么：都答在说为什么。"""
    return {"parts": [{"no": int(n), "is": "在说为什么"} for n in re.findall(r"^(\d+) ", prompt.split("<<<\n")[3], re.M)]}


def fill_none(prompt: str) -> dict:
    """填 values：每一条都说没有要换的（编号从提示词里“编号：一句”那几行取）。"""
    body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
    from local_helper.secretary import rules, standing
    extra = {"rule": rules.NONE, "terms": standing.NONE} if "- terms" in prompt else {}
    return {"lines": [{"id": x.split("：", 1)[0], "values": [], **extra} for x in body.splitlines()]}


def plain_words(prompt: str) -> dict:
    return {n: "平常的词" for n in re.findall(r"【([0-9]+) [A-Za-z]+】", prompt.split("<<<\n", 1)[1])}


class FakeLocal(Decisions):
    """本地模型。decision 用真实提示逐次生成一个动作。plan 可提供测试批次和追问数据。
    挑资料改写 → 原样的问题，
    没有实体；主动这部分的几种（摘提醒、找跟进、到点的跟进、看清单、筛口述备忘、摘要记住的事、他叫助手记的、填 values、认改动、
    归纳习惯、判断名字）和网关的认私事（默认什么都没认出）、他说没说别往外说（默认没有）、只在本机答回 self.answers
    里的（是函数就拿提示词调它）；
    prompts 记下每次的提示词。
    里的回答是 httpx.Response 的：原样回（这一个请求不收、出错）。
    down：/v1/status 和聊天都回 503（连不上）；broken：/v1/status 是好的，一问就回 500；refusing：一问就回 400（换了参数，什么都不收）；in_flight：/v1/status 说别人有几个请求在跑。"""

    def __init__(self):
        super().__init__()
        self.remind, self.remember, self.correct, self.down, self.broken, self.refusing, self.prompts = False, False, False, False, False, False, []
        self.plan = {"actions": []}
        self.in_flight = 0                  # /v1/status 说有几个请求在跑
        self.status: dict | None = None     # /v1/status 回这个（正在换程序：200，里面缺东西）
        self.answers = {SUPPLEMENT: {"publish": True}, ASKED: {"reminders": []}, INFERRED: {"followups": []}, MEMO: {"reminders": []},
                        REMEMBER: {"items": []}, WORTH: {"tells": False}, JOTS: {"items": []}, SAID: all_told, TOLD: all_answered, SWAP: CHANGED, LASTING: lasted, ORDERS: other_rules, SETTING: no_setting, STANDING: all_his, ASIDE: all_reasons, FILL: fill_none, CORRECT: {"changes": []}, WHICH: {"is": "没问这些", "n": []}, LEARN: {"kind": "unsure", "about": None, "same": [], "until": None, "on": None, "but": None},
                        SAME: {"same": []}, SCAN: {"names": []}, WORDS: plain_words, SENSITIVE: nothing, HUSH: ORDINARY, KIND: {"says": "别往外说"}, KEPT: {"told": []}, LOCAL_ANSWER: {"points": [], "open": [], "answer": "本机答的"},
                        JUDGE: {"what": "看不出是什么", "kind": "其他", "verdict": "拿不准"},
                        LOOK: {"what": "不知道", "open": "没出处", "tied": True}, KNOW: {"what": "说得出", "know": "知道"},
                        USE: {"what": "看不出", "use": "看不出"}, LEVEL: {"what": "软件", "level": "不是地方"},
                        NAME_SAID: {"kind": "其他", "verdict": "隐私"},
                        FOLLOWUP: {"done": False, "message": "上次你说的事办了吗？", "alert": "问问那件事"},
                        CHECK: {"tell": False, "message": "", "alert": ""}}
        self.prepare = {"materials": [], "question": "你好吗？", "entities": []}
        self.keywords: list[str] = []       # “定下怎么查”时给的关键词
        self.also: list[str] = []           # 同样的东西别的说法
        self.span: tuple[str | None, str | None] = (None, None)   # “定下怎么查”时给的时间段（ISO 写法）
        self.hold: tuple[object, threading.Event] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503, text="down")
        if request.url.path == "/v1/status":
            return httpx.Response(200, json=status(VISION_MODEL, busy=self.in_flight) if self.status is None else self.status)
        body = json.loads(request.content)
        if self.broken:
            return httpx.Response(500, text="broken")
        if self.refusing:
            return httpx.Response(400, text="unknown parameter")
        if body["max_tokens"] == 1:                          # ping
            return reply(body, {"answer": "1"})
        assert body["response_format"]["type"] == "json_schema"
        text = body["messages"][-1]["content"][-1]["text"]
        form = body["response_format"]["json_schema"]["schema"]["properties"]
        choosing = "action" in form and "name" in form
        thinks = not choosing and any(k in text for k in (REMEMBER, FILL, CORRECT, WHICH, LEARN, INFERRED, MEMO, FOLLOWUP, NAME_SAID, SENSITIVE, LOCAL_ANSWER, WORDS, KEPT, SWAP, STANDING, SETTING, LASTING))
        assert (body["reasoning_effort"], body["max_tokens"] > THINK_TOKENS) == (("low", True) if thinks else ("none", False))
        self.prompts.append(text)
        if choosing:
            self.decisions.append(text)
        if self.hold:
            marker, release = self.hold
            matches = choosing if marker is DECIDE else marker in text
            if matches:
                release.wait(5)
        if choosing:
            query = {"keywords": self.keywords, "from": self.span[0], "to": self.span[1], "delivery": "answer"}
            ans = self.propose(text, lambda: self.plan(text) if callable(self.plan) else self.plan, query)
            if isinstance(ans, httpx.Response):
                return ans
        elif "actions" in form:
            # The background errand extractor only proposes local changes.
            ans = self.plan(text) if callable(self.plan) else self.plan
            if isinstance(ans, dict) and set(ans) == {"question", "actions"} and ans["question"] is None:
                ans = {"actions": ans["actions"]}
        elif "定下怎么查" in text:
            ans = {"keywords": self.keywords, "from": self.span[0], "to": self.span[1]}
        elif "多半会印着的词写出来" in text:
            ans = {"words": self.also}
        else:
            ans = next((a for k, a in self.answers.items() if k in text), self.prepare)
            ans = ans(text) if callable(ans) else ans
            if isinstance(ans, httpx.Response):
                return ans
            if ans is self.prepare and "他让你记着的关于他的事" in text:     # 给了记着的事：一条都不挑
                ans = {"facts": [], **ans}
            if LOCAL_ANSWER in text and isinstance(ans, dict) and "other" in body["response_format"]["json_schema"]["schema"]["properties"]:       # 问秘书自己为什么的：没问为什么不是别的
                ans = {"other": False, **ans}
            for k in ("reminders", "changes"):           # 摘提醒、认改动都要说他接着又说了什么（after）：没写的是没再说什么
                if isinstance(ans, dict) and k in ans and all("schedule" not in x for x in ans[k]):
                    ans = {**ans, k: [{"after": "没有", **x} for x in ans[k]]}
            if isinstance(ans, dict) and "changes" in ans and "JSON 里先写 reply" in text:      # 上一轮问了他一条提醒：没写是不是在答的，指了哪条就是在答
                ans = {"reply": "在答，要改" if ans["changes"] else "不是在答", **ans}
            if isinstance(ans, dict) and "points" in ans:        # 本机答：没写他问的是清单里哪几条提醒的，就是没问提醒
                ans = {"list": [], **ans}
        text = ans if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False)      # 字符串：断在半截的回答，原样给
        return httpx.Response(200, content=b"".join(sse(text, {"prompt_tokens": 10, "completion_tokens": 5})))

    def asked(self, marker) -> list[str]:
        if marker is DECIDE:
            return list(self.decisions)
        return [t for t in self.prompts if marker in t]


class FakeCloud:
    """云端：按 answers 里的下一组一块一块地给（SSE），好好说完（finish_reason 是 stop，再给 [DONE]）。一项是 threading.Event 时
    先等它（测断线、停止）；是 {"finish": …} 时照它收尾（length、content_filter、None：没有结束标记）；是 CUT 时流停在这里；
    是异常时连接断在这里。整组是 httpx.Response：原样回。"""

    def __init__(self):
        self.answers: list[list] = []
        self.calls = 0
        self.bodies: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.bodies.append(json.loads(request.content))
        pieces = self.answers.pop(0)
        if isinstance(pieces, httpx.Response):
            return pieces

        def sse():
            finish = "stop"
            for p in pieces:
                if isinstance(p, threading.Event):
                    assert p.wait(10)
                elif p is CUT:
                    return
                elif isinstance(p, Exception):
                    raise p
                elif isinstance(p, dict):
                    finish = p["finish"]
                else:
                    yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': p}}]})}\n\n".encode()
            yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]})}\n\n".encode()
            yield b"data: [DONE]\n\n"
        return httpx.Response(200, content=sse(), headers={"content-type": "text/event-stream"})


class FakeApns:
    """APNs：记下每次请求；replies 里按顺序给（状态，reason；reason 是 bytes 时原样当回答正文），给完了回 200。"""

    def __init__(self, pub: ec.EllipticCurvePublicKey):
        self.pub, self.replies, self.got = pub, [], []

    def handle(self, request: httpx.Request) -> httpx.Response:
        claims = jwt.decode(request.headers["authorization"].removeprefix("bearer "), self.pub, algorithms=["ES256"])
        self.got.append({"url": str(request.url), "headers": dict(request.headers), "body": request.content,
                         "jwt": claims, "kid": jwt.get_unverified_header(request.headers["authorization"][7:])["kid"]})
        status, reason = self.replies.pop(0) if self.replies else (200, None)
        if isinstance(reason, bytes):
            return httpx.Response(status, content=reason)
        return httpx.Response(status, json={"reason": reason} if reason else None)


# ───────────── 入口 ─────────────

def one_at_a_time(fn):
    lock = threading.Lock()

    def run():
        with lock:
            return fn()
    return run


class Phone(Client):
    """参考客户端。改、去掉、撤销记住的一条，没另给 seen 的：他看到的就是现在的那一句（那一页刚刷新过）。"""

    def _now(self, mid: str) -> str:
        return self.env.scalar("SELECT payload->>'line' FROM records WHERE ext_id = %s AND kind IN ('chat.fact', 'chat.habit') AND erased_by IS NULL"
                               " ORDER BY t_captured DESC, seq DESC LIMIT 1", mid) or "没有这一条"

    def rewrite(self, mid: str, line: str | None, seen: str | None = None) -> dict:
        return super().rewrite(mid, line, seen or self._now(mid))

    def undo(self, mid: str, seen: str | None = None) -> dict:
        return super().undo(mid, seen or self._now(mid))


class Lh:
    """入口。now：主动这部分的钟（测试里可以拨），默认真的现在；心跳、判断名字不自己跑（测试调 beat()、judge()）；常驻任务都当在跑
    （down 里的除外）；后台循环坏了不退出进程，只记下（died）。"""

    def __init__(self, env, tmp_path: Path, *, clock=time.time, keys_dir: Path | None = None,
                 local_url: str | None = None, cloud_url: str | None = None, assistant=None, services=None, **settings):
        """local_url、cloud_url：本地模型、云端换成真的 HTTP 服务（测停止时断开连接）。"""
        self.env, self.tmp = env, tmp_path
        for url, at in ((local_url, testdb.LAN), (cloud_url, testdb.CLOUD)):
            if url and url.startswith("http://127.0.0.1"):
                testdb.declare(DSN, url, at)
        self.local, self.cloud = FakeLocal(), FakeCloud()
        p8 = ec.generate_private_key(ec.SECP256R1())                    # 假的 APNs 钥匙，测试里现生成
        (tmp_path / "AuthKey_TEST.p8").write_bytes(p8.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        self.apns = FakeApns(p8.public_key())
        self.short = Path(tempfile.mkdtemp(prefix="lh-", dir="/tmp"))      # 套接字的路径最长 104 个字节，tmp_path 太长
        self.settings = Settings(dsn=DSN, blob_dir=str(tmp_path / "archive"), dictionary=str(tmp_path / "词典.md"),
                                 diary_dir=str(tmp_path / "总结"), secretary_dir=str(keys_dir or tmp_path / "secretary"),
                                 errand_dir=str(tmp_path / "errand"),
                                 apns_team_id=TEAM, apns_topic=TOPIC, apns_key_id_sandbox=KEY_ID,
                                 apns_key_file_sandbox=str(tmp_path / "AuthKey_TEST.p8"),
                                 checklist=str(tmp_path / "检查清单.md"), about_me=str(tmp_path / "关于我.md"),
                                 habits=str(tmp_path / "我的习惯.md"), pair_socket=str(self.short / "app" / "pair.sock"),
                                 **{"cloud_key": CLOUD_KEY, **settings})
        (tmp_path / "词典.md").write_text("# 词典\n\n## 人物\n\n- 张三\n")
        Path(self.settings.secretary_dir).mkdir(mode=0o700, exist_ok=True)   # 目录已有：不跑 tmutil（一次 11 秒，单测一项）
        self.ctx = Ctx(blobs=env.ctx.blobs, embedder=env.embedder,
                       vision=None if assistant is not None else Vision(local_url or "http://192.168.1.169:8080/v1", VISION_MODEL,
                                     transport=None if local_url else serving(self.local.handle)))
        self.app = Entrance(self.settings, ctx=self.ctx, assistant=assistant, services=services,
                            cloud=Cloud(cloud_url or Settings().cloud_url, CLOUD_MODEL, CLOUD_KEY,
                                        transport=None if cloud_url else httpx.MockTransport(self.cloud.handle)),
                            apns=Apns(TEAM, TOPIC, {"sandbox": (KEY_ID, str(tmp_path / "AuthKey_TEST.p8"))},
                                      transport=httpx.MockTransport(self.apns.handle)),
                            clock=clock, wait_429=0.3, wait_5xx=0.3, now=lambda: self.now or datetime.now().astimezone(),
                            beat=1e9, working=lambda label: label not in self.down, die=lambda: self.died.append(1), judging=False)
        for name in ("screen_memos", "read_errands", "hear_typed"):       # 真的只有后台循环一个人调；测试也直接调，两边不同时跑
            setattr(self.app, name, one_at_a_time(getattr(self.app, name)))
        self.now: datetime | None = None
        self.down: set[str] = set()
        self.died: list[int] = []
        self.start()

    def start(self):
        self.server = uvicorn.Server(plists.config("secretary", self.app, port=0, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(1000):
            if self.server.started:
                break
            time.sleep(0.01)
        assert self.server.started, "入口没起来"
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/lh"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)
        for t in threading.enumerate():                 # 答完以后还有几步要写（server.after）：写完了，下一项测试才能清空这个库
            if t.name.startswith(("turn ", "resend ")):
                t.join(5)
        shutil.rmtree(self.short, ignore_errors=True)

    def scalar(self, sql: str, *args):
        return self.env.scalar(sql, *args)

    def invite(self) -> str:
        inv = cli.pair(self.env.pool, self.settings, out=io.StringIO())
        inv["local"] = self.url
        return json.dumps(inv, ensure_ascii=False)

    def client(self, platform: str = "ios", name: str = "测试 iPhone", *, pair: bool = True) -> Client:
        c = Phone.from_invite(self.invite(), platform=platform)
        c.env = self.env
        if pair:
            c.pair(name)
            c.hello()
        return c

    def beat(self, now: datetime | None = None):
        """拨钟（带这台 Mac 的时区），心跳一次。"""
        if now is not None:
            self.now = now
        asyncio.run_coroutine_threadsafe(self.app.heartbeat(), self.app.loop).result(30)

    def judge(self) -> dict:
        """判断名字的循环跑一次（names.step），返回判了什么。"""
        from local_helper.secretary import names
        return names.step(self.app)[0]

    def wait_inferred(self, conversation, turn=1):
        """The foreground reply precedes the final background audit of this turn."""
        return self.wait(lambda: self.scalar("SELECT payload FROM records WHERE kind='audit.inferred' AND ext_id=%s",
                                             f"{conversation}/{turn}"))

    def wait(self, cond, timeout: float = 10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if v := cond():
                return v
            time.sleep(0.02)
        raise AssertionError("等不到")


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def uid() -> str:
    return str(uuid.uuid4())


def revoke(env, device_id: str) -> None:
    """命令行的吊销（两条命令都是它）。"""
    with env.pool.connection() as conn:
        auth.revoke_device(conn, device_id)


def raw_post(lh: Lh, body: bytes, headers: dict) -> httpx.Response:
    return httpx.post(lh.url, content=body, headers=headers)


def raw_http(lh: Lh, headers: dict, body: bytes) -> bytes:
    """直接在套接字上发（头和正文可以对不上、可以只发一半），返回状态行。"""
    s = socket.create_connection(("127.0.0.1", lh.port))
    s.sendall(("POST /lh HTTP/1.1\r\nHost: x\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
               + "\r\n").encode() + body)
    s.settimeout(10)
    line = s.recv(100)
    s.close()
    return line


# ───────────── 验签和检查顺序（第 1.6 节）─────────────

def test_unknown_device_is_refused_before_the_body_is_read(lh):
    c = lh.client(pair=False)
    c.device_id = "dev_0123456789abcdef"
    body, headers, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    # 只发头和一半正文，不发完：入口不读正文就回 401
    assert raw_http(lh, {**headers, "content-length": str(len(body))}, body[:100]).startswith(b"HTTP/1.1 401")


def test_outer_checks(lh):
    c = lh.client()
    body, headers, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    assert httpx.get(lh.url).status_code == 404
    assert httpx.post(lh.url.replace("/lh", "/v1/status"), content=body, headers=headers).status_code == 404
    assert raw_post(lh, body, {**headers, "content-type": "application/json"}).status_code == 415
    assert raw_http(lh, {**headers, "content-length": str(2 << 20)}, body[:10]).startswith(b"HTTP/1.1 413")
    # 三个头：缺、重复、不整条匹配 → 401
    for name in ("content-digest", "signature-input", "signature"):
        assert raw_post(lh, body, {k: v for k, v in headers.items() if k != name}).status_code == 401
        assert raw_post(lh, body, {**headers, name: "x" + headers[name]}).status_code == 401
    dup = [(k, v) for k, v in headers.items()] + [("signature", headers["signature"])]
    assert httpx.post(lh.url, content=body, headers=dup).status_code == 401
    assert raw_post(lh, body, {**headers, "signature-input": headers["signature-input"].replace('tag="lh-1"',
                                                                                            'tag="lh-2"')}).status_code == 401
    # 签名不对、摘要对不上
    other = Client.from_invite(lh.invite())
    other.device_id = c.device_id
    _, bad, _, _ = other.seal("POST", "/v1/hello", {})
    assert raw_post(lh, body, {**headers, "signature": bad["signature"]}).status_code == 401
    assert raw_post(lh, body[:-1] + bytes([body[-1] ^ 1]), headers).status_code == 401
    # 原样再发一次：重放
    assert raw_post(lh, body, headers).status_code == 200
    assert raw_post(lh, body, headers).status_code == 401


def signed(c: Client, body: bytes, *, created: int | None = None) -> dict:
    return wire.signed_headers(body, c.sign_key, c.device_id, created or c.created())


def test_time_window_body_format_and_keys(lh):
    c = lh.client()
    body, _, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    r = raw_post(lh, body, signed(c, body, created=c.created() - 61))
    assert r.status_code == 400 and r.json() == {"type": "https://iana.org/assignments/http-problem-types#date"}
    assert r.headers["content-type"] == "application/problem+json"
    assert raw_post(lh, body, signed(c, body, created=c.created() + 55)).status_code == 200
    # 正文长度不是 89 + 1024 的整数倍、第 72 字节不是 00
    for bad in (body + b"x", body[:72] + b"\x01" + body[73:]):
        assert raw_post(lh, bad, signed(c, bad)).status_code == 400
    # 不在用的 key_id、别的算法：#ohttp-key
    for bad in (b"\x09" + body[1:], body[:5] + b"\x00\x01" + body[7:]):
        r = raw_post(lh, bad, signed(c, bad))
        assert r.status_code == 400 and r.json()["type"].endswith("#ohttp-key")
    # 密文被改：解不开，400 无正文
    fresh, _, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    bad = fresh[:-1] + bytes([fresh[-1] ^ 1])
    r = raw_post(lh, bad, signed(c, bad))
    assert r.status_code == 400 and r.content == b""
    # 正文超过 1 MiB、不带 Content-Length：413，断开
    big = b"\x01" * ((1 << 20) + 1)
    head = {k: v for k, v in signed(c, big).items()}
    assert raw_http(lh, {**head, "transfer-encoding": "chunked"}, f"{len(big):x}\r\n".encode() + big).startswith(
        b"HTTP/1.1 413")


def test_concurrent_replays_only_one_gets_through(lh):
    c = lh.client()
    body, headers, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(raw_post(lh, body, headers).status_code)) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(codes) == [200] + [401] * 7


def test_inner_errors_are_encrypted(lh):
    c = lh.client()
    with pytest.raises(ApiError) as e:
        c.call("GET", "/v1/nothing")
    assert (e.value.status, e.value.body["error"]) == (404, "not_found")
    with pytest.raises(ApiError) as e:
        c.call("POST", "/v1/pair", {})
    assert (e.value.status, e.value.body["error"]) == (403, "forbidden")
    # 信封不是 JSON
    cfg = wire.parse_ohttp_keys(c.ohttp_keys)[0]
    raw, ctx, enc = wire.seal_request(cfg["pub"], cfg["key_id"], [b"{" + b" " * 1023])
    r = httpx.post(lh.url, content=raw, headers=signed(c, raw))
    opener = wire.ResponseOpener(ctx, enc)
    lines = (opener.feed(r.content) + opener.close()).split(b"\n")
    assert json.loads(lines[0]) == {"status": 400} and json.loads(lines[1])["error"] == "bad_request"
    # 配对请求不能调别的接口
    p = lh.client(pair=False)
    with pytest.raises(ApiError) as e:
        p.call("POST", "/v1/hello", {"app_version": "1", "os_version": "1"}, keyid="pair")
    assert (e.value.status, e.value.body["error"]) == (403, "forbidden")


def test_python_vectors_through_the_entrance(env, tmp_path):
    """lh1-python.json 的请求走入口的全部检查（钟拨到 created、网关钥匙用向量里的），解开和向量相同。"""
    v = json.loads((VECTORS / "lh1-python.json").read_text())
    req = {**v["request"], "export_secret": v["response"]["export_secret"]}
    run_vectors(env, tmp_path, v["gateway"], v["device"]["sign_public_key"], [req], None)


@pytest.mark.skipif(not (VECTORS / "lh1-swift.json").exists(), reason="tests/vectors/lh1-swift.json 还没有（App 那边生成）")
def test_swift_vectors_through_the_entrance(env, tmp_path):
    py = json.loads((VECTORS / "lh1-python.json").read_text())
    sw = json.loads((VECTORS / "lh1-swift.json").read_text())
    assert len(sw["requests"]) >= 3
    run_vectors(env, tmp_path, py["gateway"], sw["device"]["sign_public_key"], sw["requests"], None)


def run_vectors(env, tmp_path, gateway: dict, sign_pub: str, requests: list[dict], _headers) -> None:
    keys_dir = tmp_path / "vector-keys"
    keys_dir.mkdir(mode=0o700)
    sk = wire.p256_private(bytes.fromhex(gateway["private_key"]))
    (keys_dir / "ohttp-1-20261201T000000Z.pem").write_bytes(
        sk.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    keys = Keys(keys_dir)
    assert keys.ohttp_keys().hex() == gateway["key_config"]
    clock = {"t": 0.0}
    app = Entrance(Settings(dsn=DSN, secretary_dir=str(keys_dir), about_me=str(keys_dir / "关于我.md"), dictionary=str(keys_dir / "词典.md"),
                            habits=str(keys_dir / "我的习惯.md"), checklist=str(keys_dir / "检查清单.md")), clock=lambda: clock["t"])
    app.quick_pool = env.pool
    for req in requests:
        headers = req["headers"]
        keyid = wire.INPUT_RE.fullmatch(headers["signature-input"])[2]
        clock["t"] = int(wire.INPUT_RE.fullmatch(headers["signature-input"])[1])
        with env.pool.connection() as conn:
            conn.execute("INSERT INTO devices (device_id, name, platform, sign_pub) VALUES (%s, 'v', 'ios', %s)"
                         " ON CONFLICT (device_id) DO NOTHING", (keyid, bytes.fromhex(sign_pub)))
        body = bytes.fromhex(req["body"])
        assert wire.signature_base(headers["content-digest"], headers["signature-input"]) == req["signature_base"]
        scope = {"method": "POST", "path": "/lh", "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
        sent = [{"type": "http.request", "body": body, "more_body": False}]

        async def receive():
            return sent.pop(0)
        caller, plaintext, hctx, enc = asyncio.run(app.outer(scope, receive, Listener()))
        assert caller.keyid == keyid and plaintext == bytes.fromhex(req["plaintext"])
        assert json.loads(plaintext) == json.loads(req["envelope"])
        if "export_secret" in req:
            assert hctx.export(wire.RES_LABEL, 32).hex() == req["export_secret"]


# ───────────── 配对（第 2 节）─────────────

def from_socket(path: str) -> str:
    """连上 pair.sock，读到对方关掉为止。"""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(path)
        return b"".join(iter(lambda: s.recv(4096), b"")).decode()


def test_pair_socket_gives_an_invite_to_this_user_only(lh, env):
    """同一台 Mac 上的 App：连上套接字拿到一行，和命令生成的一样，当场配上。"""
    path = Path(lh.settings.pair_socket)
    assert stat.S_ISSOCK(path.stat().st_mode)
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    line = from_socket(str(path))
    inv, by_command = json.loads(line), cli.pair(env.pool, lh.settings, out=io.StringIO())
    assert "\n" not in line and inv.keys() == by_command.keys() and inv["code"] != by_command["code"]
    assert all(inv[k] == by_command[k] for k in ("lh_pair", "url", "local", "ohttp_keys", "push_keys"))
    assert lh.scalar("SELECT count(*) FROM pair_codes WHERE scopes = '{chat}'") == 2
    c = Client.from_invite(json.dumps({**inv, "local": lh.url}), platform="macos")
    c.pair("我的 Mac")
    assert c.hello()["device_id"] == c.device_id
    assert json.loads(from_socket(str(path)))["code"] != inv["code"]             # 每连一次一份新的


def test_pair_socket_is_not_an_http_route(lh):
    """8091 上要不到配对码：隧道来的请求也是从 127.0.0.1 进来的。"""
    for method in ("GET", "POST"):
        for path in ("/pair", "/v1/pair", "/pair.sock"):
            assert httpx.request(method, lh.url.removesuffix("/lh") + path).status_code == 404
    assert lh.scalar("SELECT count(*) FROM pair_codes") == 0
    assert [p.pattern for _, p, _ in ROUTES if "pair" in p.pattern] == ["/v1/pair"]      # 只有用码来配对的那一个


def test_pair_socket_is_removed_on_exit_and_replaced_when_left_over(lh):
    path = Path(lh.settings.pair_socket)
    lh.server.should_exit = True
    lh.thread.join(10)
    assert not path.exists() and path.parent.exists()
    with socket.socket(socket.AF_UNIX) as left:                                  # 上次被 kill -9，留下一个没人听的
        left.bind(str(path))
    os.chmod(path.parent, 0o755)
    lh.start()
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    assert json.loads(from_socket(str(path)))["lh_pair"] == 1


def test_an_entrance_without_a_pair_socket_path_does_not_start(env, tmp_path, monkeypatch):
    """正式的路径只从 .env 那条路来：测试忘了给，入口起不来，不会占掉正式的那个。"""
    assert Settings().pair_socket is None
    monkeypatch.delenv("LOCAL_HELPER_PAIR_SOCKET")
    assert Settings.from_env().pair_socket.endswith("/Library/Application Support/bid.smarttally.secretary/pair.sock")
    with pytest.raises(TypeError):
        asyncio.run(pairing.listen(env.pool, Settings(dsn=DSN), Keys(tmp_path)))


def test_pairing_invite_and_codes(lh, env):
    out = io.StringIO()
    inv = cli.pair(env.pool, lh.settings, out=out)
    text = out.getvalue()
    line = json.dumps(inv, ensure_ascii=False, separators=(",", ":"))
    assert line in text.splitlines() and ("▀" in text or "▄" in text or "█" in text)   # 二维码，下面是同样内容的一行
    assert "iPhone" in text and "Mac 版" not in text and "粘" not in text
    assert set(inv) == {"lh_pair", "url", "local", "code", "ohttp_keys", "push_keys", "exp_ms"}
    assert inv["lh_pair"] == 1 and inv["local"] == "http://127.0.0.1:8091/lh" and inv["url"] == ""
    keys = wire.parse_ohttp_keys(wire.unb64(inv["ohttp_keys"]))
    assert len(wire.unb64(inv["ohttp_keys"])) == 76 and keys[0]["key_id"] == lh.app.keys.ohttp[0].id
    assert inv["push_keys"] == [{"k": 1, "pub": wire.b64(lh.app.keys.push[0].pub)}]
    assert 14 * 60_000 < inv["exp_ms"] - ledger.now_ms() <= 15 * 60_000
    assert lh.scalar("SELECT scopes FROM pair_codes") == ["chat"]
    assert lh.scalar("SELECT count(*) FROM pair_codes WHERE code_sha256 = %s",
                     __import__("hashlib").sha256(inv["code"].encode()).hexdigest()) == 1

    inv["local"] = lh.url
    c = Client.from_invite(json.dumps(inv), platform="ios")
    out = c.pair("我的 iPhone", os_version="iOS 27.1")
    assert out["device_id"].startswith("dev_") and out["protocol"] == 1 and abs(c.offset_ms) < 1000
    row = env.scalar("SELECT row_to_json(d) FROM devices d WHERE device_id = %s", c.device_id)
    row["sign_pub"] = bytes.fromhex(row["sign_pub"][2:])
    assert (row["name"], row["platform"], bytes(row["sign_pub"]), row["push_k"]) == (
        "我的 iPhone", "ios", wire.p256_public(c.sign_key), 1)
    hello = c.hello()
    assert hello["device_id"] == c.device_id and hello["protocols"] == [1]
    assert hello["ohttp_keys"] == inv["ohttp_keys"] and hello["push_keys"] == inv["push_keys"]

    # 码用过：再配一次。没有别的码 → 外层 401；有别的码 → 403 bad_code
    again = Client.from_invite(json.dumps(inv))
    with pytest.raises(OuterError) as e:
        again.pair("又一台")
    assert e.value.status == 401
    lh.invite()
    with pytest.raises(ApiError) as e:
        again.pair("又一台")
    assert (e.value.status, e.value.body["error"]) == (403, "bad_code")


def test_wrong_codes_burn_all_codes_and_expired_codes(lh):
    good = Client.from_invite(lh.invite())
    for _ in range(5):
        bad = Client.from_invite(lh.invite())
        bad.code = "0000-0000-0000"
        with pytest.raises(ApiError) as e:
            bad.pair("猜码的")
        assert e.value.body["error"] == "bad_code"
    with pytest.raises(OuterError) as e:                 # 错满 5 次：所有没用的码都作废了
        good.pair("我的")
    assert e.value.status == 401
    late = Client.from_invite(lh.invite())
    with lh.env.pool.connection() as conn:
        conn.execute("UPDATE pair_codes SET expires_at = now() - interval '1 second'")
    with pytest.raises(OuterError):
        late.pair("过期的")
    mac = lh.client("macos", "Mac mini")                  # 新生成的码照样能用
    assert lh.scalar("SELECT push_pub IS NULL FROM devices WHERE device_id = %s", mac.device_id)


def test_swapped_public_key_fails(lh):
    """中间人换掉请求里的签名公钥（或外层签名）：验不过，码不算用掉。"""
    c = Client.from_invite(lh.invite())
    real = c.sign_key
    c.sign_key = ec.generate_private_key(ec.SECP256R1())     # 外层用另一把钥匙签
    orig = c.seal

    def seal(method, path, body, **kw):
        if path == "/v1/pair":
            body = {**body, "sign_pub": wire.b64(wire.p256_public(real))}
        return orig(method, path, body, **kw)
    c.seal = seal
    with pytest.raises(ApiError) as e:
        c.pair("中间人")
    assert (e.value.status, e.value.body["error"]) == (400, "bad_request")
    c.seal, c.sign_key = orig, real
    assert c.pair("我的")["device_id"]                         # 码还在


# ───────────── 发消息、流式回答（第 3.3 节）─────────────

def test_message_stream(lh):
    c = lh.client()
    conv, mid = uid(), uid()
    lh.cloud.answers.append(["你好，", "我很好。"])
    st = follow(c.send(conv, mid, "你好吗？\n第二行"))
    evs = st["events"]
    assert evs[0]["type"] == "accepted" and evs[0]["n"] == 0 and evs[0]["turn"] == 1
    assert evs[0]["conversation"]["id"] == conv and evs[0]["conversation"]["title"] == "你好吗？\n第二行"[:20]
    msg = evs[0]["message"]
    assert (msg["id"], msg["role"], msg["device_id"], msg["turn"], msg["text"]) == (mid, "user", c.device_id, 1,
                                                                                  "你好吗？\n第二行")
    assert [e["stage"] for e in evs if e["type"] == "stage"] == ["search", "pseudonymize", "cloud"]
    assert [e["n"] for e in evs if "n" in e] == list(range(len([e for e in evs if "n" in e])))
    done = st["end"]
    assert done["type"] == "done" and st["text"] == "你好，我很好。" == done["message"]["text"]
    assert done["message"]["id"] == f"{conv}/1" and done["turn"]["status"] == "done"
    assert done["turn"]["question_message_id"] == mid and done["turn"]["cloud_called"] is True
    assert done["outgoing"]["model"] == CLOUD_MODEL and done["took_ms"]["total"] >= 0
    assert "".join(e["text"] for e in evs if e["type"] == "delta") == "你好，我很好。"
    # 总账：chat.conversation、chat.message（记在发的设备名下），gateway.turn（秘书网关写的）
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'"))        # 答完以后那几样都跑过了
    assert lh.scalar("SELECT json_agg(kind ORDER BY seq) FROM records WHERE source_id = 'secretary' AND kind <> 'audit.told'") == [
        "chat.conversation", "chat.message", "audit.correct", "audit.asked", "audit.remember", "audit.inferred"]          # 平常的问答：不摘提醒，答完找一次跟进（没找到）
    assert lh.local.asked(ASKED) == [] and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    assert lh.scalar("SELECT device_id FROM records WHERE kind = 'chat.message'") == c.device_id
    assert lh.scalar("SELECT json_agg(payload->>'status' ORDER BY seq) FROM records WHERE kind = 'gateway.turn'") == [
        "sent", "done"]
    assert lh.scalar("SELECT payload->>'asked_by' FROM records WHERE kind = 'gateway.turn' LIMIT 1") == c.device_id
    # 同一个 message_id 重发：不新建，回放；内容不同：409
    again = follow(c.send(conv, mid, "你好吗？\n第二行"))
    assert again["text"] == "你好，我很好。" and again["events"][0]["n"] == 0
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.message'") == 1
    with pytest.raises(ApiError) as e:
        list(c.send(conv, mid, "别的话"))
    assert (e.value.status, e.value.body["error"]) == (409, "id_conflict")
    # 第二轮
    lh.cloud.answers.append(["第二轮"])
    st2 = follow(c.send(conv, uid(), "再问"))
    assert st2["events"][0]["turn"] == 2 and "conversation" not in st2["events"][0] and st2["text"] == "第二轮"
    # 看一轮：发给云端的原文、代号对照、用时
    t = c.turn(conv, 1)
    assert t["turn"] == done["turn"] and t["record"]["status"] == "done" and t["record"]["outgoing"]["messages"]
    assert set(t["freshness"]) == {"secretary", "mac:gateway"} and t["freshness"]["secretary"]["last_event"]
    # 字段不对
    for body, code in (({"conversation_id": conv, "message_id": uid(), "text": " "}, (400, "bad_request")),
                       ({"conversation_id": conv, "message_id": uid(), "text": "字" * 20001}, (413, "too_long")),
                       ({"conversation_id": conv.upper(), "message_id": uid(), "text": "x"}, (400, "bad_request"))):
        with pytest.raises(ApiError) as e:
            list(c.stream("POST", "/v1/messages", body))
        assert (e.value.status, e.value.body["error"]) == code


def test_deltas_are_merged_and_paced(lh, monkeypatch):
    writes = []
    real = Reply.write

    async def write(self, lines, *, final=False):
        await real(self, lines, final=final)
        writes.append(time.monotonic())
    monkeypatch.setattr(Reply, "write", write)
    c = lh.client()
    writes.clear()
    lh.cloud.answers.append(["a"] * 40)
    st = follow(c.send(uid(), uid(), "快点答"))
    deltas = [e for e in st["events"] if e["type"] == "delta"]
    assert st["text"] == "a" * 40 and len(deltas) < 40                 # 攒在 250 毫秒里的 delta 合成了一个
    assert [e["n"] for e in st["events"] if "n" in e] == list(range(len([e for e in st["events"] if "n" in e])))
    gaps = [b - a for a, b in zip(writes, writes[1:])]
    assert gaps and min(gaps) >= 0.24                                  # 每 250 毫秒最多写一块


def test_disconnect_events_and_resend(lh):
    c = lh.client()
    other = lh.client("macos", "Mac mini")
    conv, mid = uid(), uid()
    gate = threading.Event()
    lh.cloud.answers.append(["前半段，", gate, "后半段。"])
    stream = c.send(conv, mid, "讲个故事")
    seen = {"n": -1, "text": "", "end": None, "events": []}
    for ev in stream:                                               # 收到前半段就断线
        follow(iter([ev]), seen)
        if ev["type"] == "delta":
            break
    stream.close()
    assert seen["text"] == "前半段，"
    # 后台照样跑：另一台设备从头接着收（after -1），又一台带 after
    gate.set()
    full = follow(other.events(conv, 1))
    assert full["text"] == "前半段，后半段。" and full["events"][0]["type"] == "accepted"
    rest = follow(c.events(conv, 1, after=seen["n"]), seen)
    assert rest["text"] == "前半段，后半段。" and rest["end"]["type"] == "done"
    # 发起的那台在 done 之前断了：推给 iPhone（这台 iPhone 登记了令牌）
    # （令牌登记在 done 之后，所以这一轮不推；下面那轮推）
    c.push_token("ab" * 32)
    gate2 = threading.Event()
    lh.cloud.answers.append(["慢", gate2, "的回答"])
    s2 = c.send(conv, uid(), "再来")
    for ev in s2:
        if ev["type"] == "delta":
            break
    s2.close()
    gate2.set()
    got = lh.wait(lambda: lh.apns.got)
    push = c.open_push(got[0]["body"])
    assert push["type"] == "answer" and push["conversation_id"] == conv and push["message_id"] == f"{conv}/2"
    assert push["body"] == "慢的回答" and push["title"] == "秘书"
    # 同一个 message_id 重发 = 回放
    again = follow(c.send(conv, mid, "讲个故事"))
    assert again["text"] == "前半段，后半段。"
    # 不在内存里了（入口重启、或结束超过 10 分钟）：只回 accepted 和 done
    lh.app.runs.clear()
    replay = follow(c.events(conv, 1, after=3))
    assert [(e["n"], e["type"]) for e in replay["events"]] == [(0, "accepted"), (1, "done")]
    assert replay["text"] == "前半段，后半段。"


def cut_off(c, *said) -> None:
    """发一句，收到第一段就断线（关得好好的）。"""
    stream = c.send(*said)
    for ev in stream:
        if ev["type"] == "delta":
            break
    stream.close()


def test_a_turn_that_fails_after_he_left_is_told(lh, env):
    """他问完就锁了手机，这一轮没答完：推一句写死的，不抄他的字、不经过本机模型；他自己点了停止的不推。"""
    c = lh.client()
    c.push_token("ab" * 32)
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["半句", gate, httpx.ReadError("编的：云端断了")])
    cut_off(c, conv, uid(), "明早九点叫我给酒店打电话")
    lh.local.down = True                                            # 连本机模型也用不了
    gate.set()
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    assert (push["type"], push["conversation_id"], push["message_id"], push["body"]) == ("answer", conv, f"{conv}/1", told.UNANSWERED)
    lh.local.down = False
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["半句", gate, "后半句"])
    cut_off(c, conv, uid(), "讲个故事")
    c.cancel(conv, 1)
    gate.set()
    lh.wait(lambda: not lh.app.running)
    time.sleep(0.5)
    assert len(lh.apns.got) == 1


@pytest.mark.parametrize("back", [True, False])
def test_a_turn_cut_by_a_restart_is_told(lh, env, tmp_path, monkeypatch, back):
    """答到一半入口重启：App 回来同步到了的不推，没回来的推。"""
    monkeypatch.setattr(server, "HEARD", 1.0)
    c = lh.client()
    c.push_token("ab" * 32)
    conv = uid()
    lh.app._accept(c.device_id, conv, uid(), "明早九点叫我给酒店打电话", "Europe/London", None)      # 写下了，还没答
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    c.url = again.url
    try:
        if back:
            c.sync(c.sync("0")["cursor"])
            time.sleep(1.5)
            assert again.apns.got == []
        else:
            assert c.open_push(again.wait(lambda: again.apns.got)[0]["body"])["body"] == told.UNANSWERED
    finally:
        again.stop()


@pytest.mark.parametrize("alive", [True, False])
def test_an_open_connection_does_not_prove_he_got_it(lh, monkeypatch, alive):
    """手机没信号，连接断了入口看不出来：过一会儿没再来同步，就推。连着的 App 会带着更大的游标再来：不推。"""
    monkeypatch.setattr(server, "HEARD", 1.0)
    c = lh.client()
    c.push_token("ab" * 32)
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["慢", gate, "的回答"])
    hanging = c.send(conv, uid(), "讲个故事")                          # 一直没关，也没人收
    next(hanging)
    again = c.events(conv, 1)                                        # 换了网又接着收，锁屏时关得好好的
    next(again)
    again.close()
    c.sync("0")
    gate.set()
    if alive:
        got = lh.wait(lambda: [i for i in c.sync("0")["items"] if i.get("message", {}).get("id") == f"{conv}/1"])
        assert got
        c.sync(c.sync("0")["cursor"])
        time.sleep(1.5)
        assert lh.apns.got == []
    else:
        assert c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])["body"] == "慢的回答"
    hanging.close()


def test_a_body_that_never_ends_is_cut_when_the_window_ends(env, tmp_path):
    """有配对码的那几分钟，谁都能用 keyid="pair" 占着一条连接慢慢发正文：到时间窗的头就断。"""
    lh = Lh(env, tmp_path, clock=lambda: time.time() + server.WINDOW - 1)      # 头来的时候只差 1 秒就过了
    try:
        c = lh.client(pair=False)
        body, headers, _, _ = c.seal("POST", "/v1/pair", {}, keyid="pair")
        t0 = time.monotonic()
        assert raw_http(lh, {**headers, "content-length": str(len(body))}, body[:100]).startswith(b"HTTP/1.1 408")
        assert time.monotonic() - t0 < 5
        lh.wait(lambda: not lh.app.listeners["pair"])
    finally:
        lh.stop()


def test_turn_running_and_cancel(lh):
    c = lh.client()
    mac = lh.client("macos", "Mac mini")
    conv, gate = uid(), threading.Event()
    lh.cloud.answers.append(["开头", gate, "不该出现"])
    stream = c.send(conv, uid(), "说很长的话")
    for ev in stream:
        if ev["type"] == "delta":
            break
    with pytest.raises(ApiError) as e:
        list(mac.send(conv, uid(), "插一句"))
    assert (e.value.status, e.value.body["error"], e.value.body["turn"]) == (409, "turn_running", 1)
    threading.Timer(0.3, gate.set).start()
    out = mac.cancel(conv, 1)                          # 另一台设备也能停
    assert out["turn"]["status"] == "failed" and out["turn"]["error"] == "cancelled"
    assert out["turn"]["error_code"] == "cancelled"
    rest = follow(stream)
    assert rest["end"] == {"n": rest["end"]["n"], "type": "error", "error": "cancelled", "detail": "cancelled"}
    assert lh.scalar("SELECT payload->>'status' FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1") == "failed"
    assert mac.cancel(conv, 1)["turn"] == out["turn"]       # 已结束：原样回
    with pytest.raises(ApiError) as e:
        mac.cancel(conv, 9)
    assert e.value.status == 404


def test_without_a_cloud_key_turns_are_answered_here(lh):
    """没配云端的 key：每一轮在本机答，不出“发不发云端”的卡片；hello 告诉 App 没有云端。"""
    c = lh.client()
    assert c.hello()["cloud"] is True
    lh.app.cloud = None
    assert c.hello()["cloud"] is False
    conv = uid()
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "2026 年 12 月 9 日（星期二）早上。"}
    got = follow(c.send(conv, uid(), "我的降压药该什么时候吃"))
    assert [e["stage"] for e in got["events"] if e["type"] == "stage"] == ["search", "local"]
    assert "".join(e["text"] for e in got["events"] if e["type"] == "delta") == "2026 年 12 月 9 日（星期二）早上。"
    assert got["text"] == got["end"]["message"]["text"] == lh.local.answers[LOCAL_ANSWER]["answer"]
    assert got["end"]["outgoing"] is None  # 原回答与流、账本一致，内核不改写星期。
    turn = got["end"]["turn"]
    assert (turn["answered_by"], turn["cloud_called"], turn["model"]) == ("local", False, VISION_MODEL)
    d = c.turn(conv, 1)
    assert d["record"]["no_cloud"] is True and "没配云端的 key" in str([x for x in d["explain"] if x["title"] == "发不发云端"])
    assert "换代号" not in [x["title"] for x in d["explain"]]
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.inferred'"))        # 答完以后那几样都跑过了
    assert lh.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.learn', 'chat.proactive')") == 0


def test_no_model_at_all_is_reported_and_nothing_is_written(lh):
    c = lh.client()
    lh.app.ctx.vision = None
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), "你好"))
    assert (e.value.status, e.value.body["error"]) == (503, "unavailable")
    assert "LOCAL_HELPER_VISION_URL" in e.value.body["detail"]
    assert lh.scalar("SELECT count(*) FROM records WHERE source_id IN ('secretary', 'mac:gateway') AND kind <> 'audit.told'") == 0


def test_interrupted_turns_are_closed_on_restart(lh, env, tmp_path):
    """入口重启前没答完的轮次：第 1 轮已经发到云端（有 sent 版），第 2 轮还在查资料（只有你的消息）。"""
    c = lh.client()
    conv, m1, m2, t = uid(), uid(), uid(), ledger.now_ms()
    code = {"code": "<人物1>", "category": "人物", "value": "张三", "turn": 1}
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, c.device_id, [
            ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": "问"}, t),
            ledger.record(MESSAGE, m1, {"conversation_id": conv, "message_id": m1, "text": "问", "turn": 1}, t),
            ledger.record(MESSAGE, m2, {"conversation_id": conv, "message_id": m2, "text": "再问", "turn": 2}, t)], 1 << 20)
        ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record("gateway.turn", f"{conv}/1", {
            "conversation": conv, "turn": 1, "status": "sent", "error": None, "error_code": None, "cloud_called": True,
            "question": "问", "codes": [code], "outgoing": {"model": CLOUD_MODEL, "messages": []}}, t,
            source="mac:gateway")], 1 << 20)
    lh.stop()
    again = Lh(env, tmp_path, keys_dir=tmp_path / "secretary")
    try:
        rows = env.scalar("SELECT json_agg(json_build_object('d', device_id, 'p', payload) ORDER BY seq) FROM records"
                          " WHERE kind = 'gateway.turn' AND payload->>'status' = 'failed'")
        one, two = sorted(rows, key=lambda r: r["p"]["turn"])
        assert one["d"] == two["d"] == GATEWAY                     # 记在秘书网关的设备名下：网关读历史认它
        assert (one["p"]["error"], one["p"]["error_code"], one["p"]["cloud_called"]) == ("interrupted", "interrupted", True)
        assert one["p"]["codes"] == [code] and one["p"]["outgoing"]["model"] == CLOUD_MODEL   # 照前一版，只改状态
        assert (two["p"]["error_code"], two["p"]["cloud_called"], two["p"]["question"]) == ("interrupted", False, "再问")
        assert env.scalar("SELECT count(*) FROM chat_turns WHERE status = 'failed'") == 2
        c.url = again.url
        st = follow(c.events(conv, 1))
        assert [e["type"] for e in st["events"]] == ["accepted", "error"] and st["end"]["error"] == "interrupted"
        turn = [i["turn"] for i in c.sync("0")["items"] if i["type"] == "turn"][-1]
        assert (turn["status"], turn["error_code"], turn["answer_message_id"]) == ("failed", "interrupted", None)
        assert c.turn(conv, 2)["record"]["outgoing"] is None       # 没发到云端：outgoing 是 null
    finally:
        again.stop()


# ───────────── 同步（第 3.2 节）─────────────

def test_sync(lh, env):
    c = lh.client()
    assert c.sync("0")["items"] == [] and c.sync("0")["cursor"] == "0"
    conv = uid()
    lh.cloud.answers.append(["答"])
    follow(c.send(conv, uid(), "问"))
    page = c.sync("0")
    kinds = [(i["type"], i["seq"]) for i in page["items"]]
    assert [k for k, _ in kinds] == ["conversation", "message", "turn", "turn", "message"]
    assert kinds[3][1] == kinds[4][1]                         # 答完：同一个 seq 两条（turn 和回答）
    assert page["cursor"] == str(kinds[-1][1]) and page["more"] is False
    turn = page["items"][3]["turn"]
    assert turn["status"] == "done" and turn["answer_message_id"] == f"{conv}/1" and turn["ended_ms"] >= turn["started_ms"]
    assert page["items"][4]["message"]["text"] == "答" and page["items"][4]["message"]["role"] == "assistant"
    # limit=1：同一个 seq 的两条不拆开
    p1 = c.sync(str(kinds[2][1]), limit=1)
    assert [i["type"] for i in p1["items"]] == ["turn", "message"] and p1["more"] is False
    p0 = c.sync("0", limit=2)
    assert len(p0["items"]) == 2 and p0["more"] is True
    # 8090 的 /v1/gateway/ask 问的（不是 App 的对话）不进来
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, GATEWAY, [ledger.record(
            "gateway.turn", "c9/1", {"conversation": "c9", "turn": 1, "status": "done", "answer": "x"}, ledger.now_ms(),
            source="mac:gateway")], 1 << 20)
    assert c.sync(page["cursor"])["items"] == []
    # 游标比最新的还大
    with pytest.raises(ApiError) as e:
        c.sync("99999999")
    assert (e.value.status, e.value.body["error"]) == (409, "cursor_reset")
    # 长轮询：有新东西马上回
    t0 = time.monotonic()
    threading.Timer(0.5, lambda: cli.remind(env.pool, lh.settings, "交房租", within="1h")).start()
    got = c.sync(page["cursor"], wait=20)
    assert 0.4 < time.monotonic() - t0 < 5
    assert [i["type"] for i in got["items"]] == ["conversation", "reminder"]
    assert got["items"][0]["conversation"] == {"id": INBOX, "title": "秘书", "created_ms": got["items"][0]["conversation"]["created_ms"]}
    # 没有新东西：等满 wait 秒空手回
    t0 = time.monotonic()
    assert c.sync(got["cursor"], wait=1)["items"] == []
    assert time.monotonic() - t0 >= 1


def test_sync_pages_stay_under_1_mib(lh, env):
    c = lh.client()
    conv = uid()
    with env.pool.connection() as conn:
        for i in range(30):
            ledger.append(conn, env.ctx.blobs, c.device_id, [ledger.record(MESSAGE, uid(), {
                "conversation_id": conv, "message_id": "m", "text": "长" * 19_000, "turn": i + 1}, ledger.now_ms())], 1 << 24)
    p = c.sync("0", limit=1000)
    assert 0 < len(p["items"]) < 30 and p["more"] is True
    assert len(json.dumps(p["items"], ensure_ascii=False).encode()) <= (1 << 20) + 60_000
    seen = len(p["items"])
    while p["more"]:
        p = c.sync(p["cursor"], limit=1000)
        seen += len(p["items"])
    assert seen == 30


# ───────────── 吊销（第 2.5 节）─────────────

def test_revoke_cuts_requests_connections_and_pushes(lh, env):
    c = lh.client()
    c.push_token("cd" * 32)
    result = {}

    def long_poll():
        try:
            c.sync(c.sync("0")["cursor"], wait=30)
        except OuterError as e:
            result["poll"] = e.status
    gate = threading.Event()
    lh.cloud.answers.append(["开头", gate, "结尾"])
    stream = c.send(uid(), uid(), "问")
    for ev in stream:
        if ev["type"] == "delta":
            break
    t = threading.Thread(target=long_poll)
    t.start()
    time.sleep(0.5)
    t0 = time.monotonic()
    revoke(env, c.device_id)
    t.join(10)
    assert result["poll"] == 401 and time.monotonic() - t0 < 5        # 长轮询马上断
    with pytest.raises(Exception):                                     # 流式回答马上断：没有最后一块
        follow(stream)
    gate.set()
    with pytest.raises(OuterError) as e:
        c.hello()
    assert e.value.status == 401
    assert env.scalar("SELECT reason FROM push_tokens WHERE device_id = %s", c.device_id) == "revoked"
    time.sleep(0.5)
    assert lh.apns.got == []                                           # 推送不再发
    out = io.StringIO()
    cli.devices(env.pool, out=out)
    assert c.device_id in out.getvalue() and "已吊销" in out.getvalue()


# ───────────── 推送（第 4 节）─────────────

def test_push_payload_and_apns_answers(lh, env):
    c = lh.client()
    c.push_token("AB" * 32, "sandbox")
    c.push_token("ab" * 32, "sandbox")                                  # 同一个令牌再登记：不变
    assert env.scalar("SELECT count(*) FROM push_tokens") == 1
    mac = lh.client("macos", "Mac mini")
    with pytest.raises(ApiError) as e:
        mac.push_token("ef" * 32)
    assert e.value.body["error"] == "forbidden"

    async_send = lh.app.pusher.send

    def push(body: str):
        fut = asyncio.run_coroutine_threadsafe(async_send("proactive", INBOX, uid(), "秘书", body), lh.app.loop)
        tasks = fut.result(5)
        for t in tasks:
            asyncio.run_coroutine_threadsafe(asyncio.wait_for(asyncio.shield(t), 10), lh.app.loop).result(15)

    push("短")
    push("长" * 300)
    a, b = lh.apns.got
    assert len(a["body"]) == len(b["body"]) and len(a["body"]) < 4096         # 载荷长度固定
    assert c.open_push(a["body"])["body"] == "短" and c.open_push(b["body"])["body"].endswith("…")
    h = a["headers"]
    assert a["url"] == f"https://api.sandbox.push.apple.com/3/device/{'ab' * 32}"
    assert (h["apns-push-type"], h["apns-topic"], h["apns-priority"]) == ("alert", TOPIC, "10")
    assert 86000 < int(h["apns-expiration"]) - time.time() <= 86400 and uuid.UUID(h["apns-id"])
    assert a["kid"] == KEY_ID and a["jwt"]["iss"] == TEAM and abs(a["jwt"]["iat"] - time.time()) < 60
    assert a["headers"]["authorization"] == b["headers"]["authorization"]       # JWT 复用
    payload = json.loads(a["body"])
    assert payload["aps"] == {"alert": {"title": "秘书", "body": "有新消息"}, "mutable-content": 1, "sound": "default"}

    # JWT 过期：换一个，重试一次（同一个 apns-id）
    lh.apns.got.clear()
    lh.apns.replies = [(403, "ExpiredProviderToken")]
    push("x")
    assert [g["headers"]["apns-id"] for g in lh.apns.got] == [lh.apns.got[0]["headers"]["apns-id"]] * 2
    # 429：过一会儿再试；5xx：再试，间隔翻倍
    lh.apns.got.clear()
    lh.apns.replies = [(429, "TooManyRequests"), (503, "ServiceUnavailable"), (500, "InternalServerError")]
    push("y")
    times = [g for g in lh.apns.got]
    assert len(times) == 4
    # 其他：不重试
    lh.apns.got.clear()
    lh.apns.replies = [(400, "BadTopic")]
    push("z")
    assert len(lh.apns.got) == 1
    # 每发一次记一版 push.sent
    versions = env.scalar("SELECT json_agg(payload->>'status' ORDER BY seq) FROM records WHERE kind = %s", PUSH_SENT)
    assert versions == ["200", "200", "403", "200", "429", "503", "500", "200", "400"]
    # 令牌作废：不再推
    lh.apns.got.clear()
    lh.apns.replies = [(410, "Unregistered")]
    push("w")
    assert env.scalar("SELECT reason FROM push_tokens WHERE invalid_at IS NOT NULL") == "Unregistered"
    push("v")
    assert len(lh.apns.got) == 1
    # 发出去的东西：push.sent 里有明文摘要；不进同步
    assert all(i["type"] != "push" for i in c.sync("0")["items"])


def test_apns_jwt_is_reused_and_renewed(tmp_path):
    """JWT 用之前看 iat：超过 50 分钟换新的；Apple 回 403 要求换时换一个新的，离上次换不到 20 分钟就还用原来的
    （换得太勤，Apple 回 429 TooManyProviderTokenUpdates，一条都推不出去）。"""
    p8 = ec.generate_private_key(ec.SECP256R1())
    (tmp_path / "k.p8").write_bytes(p8.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    now = {"t": 1_800_000_000.0}
    a = Apns(TEAM, TOPIC, {"sandbox": (KEY_ID, str(tmp_path / "k.p8"))}, clock=lambda: now["t"])
    first = a.token("sandbox")
    assert jwt.decode(first, p8.public_key(), algorithms=["ES256"], options={"verify_iat": False}) == {
        "iss": TEAM, "iat": 1_800_000_000}
    now["t"] += 10 * 60
    assert a.token("sandbox") == first
    assert {a.token("sandbox", renew=True) for _ in range(3)} == {first}
    now["t"] += 10 * 60
    second = a.token("sandbox", renew=True)
    assert second != first and a.token("sandbox") == second == a.token("sandbox", renew=True)
    now["t"] += 49 * 60
    assert a.token("sandbox") == second
    now["t"] += 2 * 60
    assert a.token("sandbox") not in (first, second)


def test_push_test_command(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    out = io.StringIO()
    assert cli.push_test(env.pool, lh.settings, wait=10, out=out) == 0
    assert c.open_push(lh.apns.got[0]["body"])["body"] == "这是一条测试推送。"
    assert "Apple 回 200" in out.getvalue()


# ───────────── 提醒（第 3.4 节）─────────────

def test_reminders_fire_and_change(lh, env):
    c = lh.client()
    c.push_token("ab" * 32)
    r = cli.remind(env.pool, lh.settings, "交房租", within="1s", tz="Europe/London")
    fired = lh.wait(lambda: env.scalar("SELECT (SELECT payload FROM records WHERE kind = 'chat.proactive' LIMIT 1)"))
    assert fired["reason"] == "reminder" and fired["reminder_id"] == r["reminder_id"] and fired["text"] == "提醒：交房租"
    assert fired["conversation_id"] == INBOX
    push = c.open_push(lh.wait(lambda: lh.apns.got)[0]["body"])
    assert (push["type"], push["title"], push["body"], push["message_id"]) == ("proactive", "提醒", "交房租",
                                                                           fired["message_id"])
    items = c.sync("0")["items"]
    msg = [i["message"] for i in items if i["type"] == "message"][-1]
    assert msg["proactive"] is True and msg["turn"] is None and msg["reminder_id"] == r["reminder_id"]
    rem = [i["reminder"] for i in items if i["type"] == "reminder"][-1]
    assert rem["status"] == "active" and rem["fired_ms"] and rem["tz"] == "Europe/London"
    # 推迟：fired_ms 清空，到新时间再发
    out = c.reminder(r["reminder_id"], due_ms=ledger.now_ms() + 1000)["reminder"]
    assert out["status"] == "active" and out["fired_ms"] is None
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive'") == 2)
    # 标完成；取消；不存在
    assert c.reminder(r["reminder_id"], status="done")["reminder"]["status"] == "done"
    r2 = cli.remind(env.pool, lh.settings, "不会发", within="1s")
    assert c.reminder(r2["reminder_id"], status="cancelled")["reminder"]["status"] == "cancelled"
    time.sleep(2)
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive'") == 2
    for bad in ({"status": "active"}, {"status": "done", "due_ms": 1}, {}):
        with pytest.raises(ApiError) as e:
            c.reminder(r["reminder_id"], **bad)
        assert e.value.body["error"] == "bad_request"
    with pytest.raises(ApiError) as e:
        c.reminder("nope", status="done")
    assert e.value.status == 404
    # 投影器 chat 清空重算后一样
    before = env.scalar("SELECT json_agg(r ORDER BY reminder_id) FROM chat_reminders r")
    with env.pool.connection() as conn:
        conn.execute("UPDATE projections SET version = -1 WHERE name = 'chat'")
    lh.app.catch_up()
    assert env.scalar("SELECT json_agg(r ORDER BY reminder_id) FROM chat_reminders r") == before


# ───────────── 换钥匙（第 2.4 节）─────────────

def test_keys_dir_is_private_and_excluded_from_time_machine(tmp_path):
    keys = Keys(tmp_path / "secretary")
    assert keys.rotate() is True and [k.id for k in keys.ohttp] == [1] and [k.id for k in keys.push] == [1]
    root = tmp_path / "secretary"
    assert oct(root.stat().st_mode & 0o777) == "0o700"
    assert all(oct(p.stat().st_mode & 0o777) == "0o600" for p in root.glob("*.pem")) and len(list(root.glob("*.pem"))) == 2
    out = subprocess.run(["tmutil", "isexcluded", str(root)], capture_output=True, text=True, check=True).stdout
    assert out.startswith("[Excluded]")
    assert Keys(root).rotate() is False                                # 再起一次：钥匙还是那两把


@pytest.mark.parametrize("step", ["write", "replace"])
def test_a_power_cut_while_a_key_is_written(tmp_path, monkeypatch, step):
    """写到一半、还没改名就断电：目录里没有半把钥匙，下次启动照常，旧的那几把还在。"""
    keys, now = Keys(tmp_path / "secretary"), datetime.now(timezone.utc)
    keys.rotate(now)
    before = {p.name: p.read_bytes() for p in keys.root.glob("*.pem")}

    class PowerCut(Exception):
        pass

    def cut(*_a, **_k):
        raise PowerCut
    with monkeypatch.context() as m:
        m.setattr(os, "fsync" if step == "write" else "replace", cut)
        with pytest.raises(PowerCut):
            keys.rotate(now + timedelta(days=31))
    assert {p.name: p.read_bytes() for p in keys.root.glob("*.pem")} == before
    again = Keys(keys.root)
    assert again.rotate(now + timedelta(days=31)) is True and [k.id for k in again.ohttp] == [2, 1]
    assert {p.suffix for p in keys.root.iterdir()} == {".pem"}              # 上次剩的半个也没留下
    assert all(oct(p.stat().st_mode & 0o777) == "0o600" for p in keys.root.iterdir())


def test_a_key_is_on_disk_before_it_has_its_name(tmp_path, monkeypatch):
    """次序：文件落盘 → 改名 → 目录落盘。换掉全部时新的先写好，旧的才删，删完目录再落盘。"""
    keys, did = Keys(tmp_path / "secretary"), []
    keys.rotate()
    fsync, replace, unlink = os.fsync, os.replace, Path.unlink
    monkeypatch.setattr(os, "fsync", lambda fd: (did.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"), fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (did.append("name"), replace(a, b))[1])
    monkeypatch.setattr(Path, "unlink", lambda p, **k: (did.append("unlink"), unlink(p, **k))[1])
    keys.reset()
    assert did == ["file", "name", "dir", "unlink", "dir"] * 2
    assert [k.id for k in keys.ohttp] == [2] and [k.id for k in keys.push] == [2]


def test_key_rotation(lh, env, tmp_path):
    keys: Keys = lh.app.keys
    root = Path(lh.settings.secretary_dir)
    assert oct(root.stat().st_mode & 0o777) == "0o700"
    assert all(oct(p.stat().st_mode & 0o777) == "0o600" for p in root.glob("*.pem"))
    c = lh.client()
    now = datetime.now(timezone.utc)
    assert keys.rotate(now + timedelta(days=10)) is False
    assert keys.rotate(now + timedelta(days=31)) is True               # 30 天：新的一把，旧的还在
    assert [k.id for k in keys.ohttp] == [2, 1] and [k.id for k in keys.push] == [2, 1]
    assert c.hello()["push_keys"][0]["k"] == 2                         # hello 拿到新的列表；旧钥匙照样能解
    assert wire.parse_ohttp_keys(c.ohttp_keys)[0]["key_id"] == 2
    assert env.scalar("SELECT push_k FROM devices WHERE device_id = %s", c.device_id) == 2
    old = Client.from_invite(lh.invite())
    old.ohttp_keys = wire.ohttp_keys([wire.key_config(1, keys.gateway(1).pub)])
    old.pair("旧钥匙配对")
    assert keys.rotate(now + timedelta(days=62)) is True               # 60 天：删掉旧的私钥文件
    assert [k.id for k in keys.ohttp] == [3, 2] and not list(root.glob("ohttp-1-*"))
    with pytest.raises(OuterError) as e:
        old.call("POST", "/v1/hello", {"app_version": "1", "os_version": "1"})
    assert (e.value.status, e.value.problem) == (400, "ohttp-key")
    # 怀疑泄露：全换，编号接着往后数，所有设备重新配对
    reset = cli.reset_keys(env.pool, lh.settings)
    assert [k.id for k in reset.ohttp] == [4] and [k.id for k in reset.push] == [4]
    lh.wait(lambda: [k.id for k in lh.app.keys.ohttp] == [4])          # 入口收到通知，重新读了钥匙
    with pytest.raises(OuterError) as e:
        c.hello()
    assert e.value.problem == "ohttp-key"
