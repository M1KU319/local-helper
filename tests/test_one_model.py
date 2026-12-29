"""在用的本机型号只有一个：除了 `local-helper model use …`，什么都不会让别的型号收到请求。

真的程序各自的进程起，照 launchd/ 里写的命令：接口、投影器、入口；还有 `local-helper ask`，装好的 Qwen Code 里的 ./ask、./do（./do 开在伪终端里）。
用的是项目的一份拷贝：.env 就是 .env.example，只换成测试的库、端口、令牌；模型那几行不动，考的就是它们。家目录是假的，里面的 Qwen Code
平常用的是另一个型号，几个小型号也都写成另一个。模型那头是 basalt.py：两个型号都有，说自己加载着另一个、平常也用另一个；来过的每个请求写的是哪个型号都记着。
子进程都关在沙箱里：只连得到本机，连不到正式的模型转发、接口、入口、向量模型；用户的家目录（他的 ~/.qwen、装着的这个项目）一个字都写不进去。话全是编的，回答照 Schema 随便填。

每一项先看 JOBS 里的每件活都真的问过，再看写的是哪个型号：一件没问，考的就是空的。
是每件活都问过，不是每个提示词都问过（学你改的那句问话、判办完了没有的后两句、`./do` 问 Gemini 以前换代号的那几句，这里走不到）：
它们写不出别的型号，靠的是问模型只有一条路，test_models.py 的 test_everything_that_asks_goes_through_the_choice 查着。没有固定等几秒的地方：等到了就往下走，到了时限还没有就是没过。
"""

from __future__ import annotations

import dataclasses
import fcntl
import importlib
import io
import json
import os
import plistlib
import pty
import random
import re
import select
import shutil
import signal
import socket
import string
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import testdb
from basalt import MODELS, Basalt, text_of
from decision_fixture import call, packet, terminal
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from privacy_decision import ORDINARY

from local_helper import inference, auth
from local_helper.api import create_app
from local_helper.client import Client as Api
from local_helper.config import PATHS, Settings
from local_helper.db import make_pool, migrate
from local_helper.projections import run_all, touch
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import cli
from local_helper.secretary.client import ApiError, Client, follow

ROOT = Path(__file__).resolve().parent.parent
IN_USE = dotenv_values(ROOT / ".env.example")["LOCAL_HELPER_VISION_MODEL"]            # 没选过的时候用的那一个；考的是别的都收不到请求，换了默认的型号也照样考
OTHER = next(m for m in MODELS if m != IN_USE)
PROGRAMS = ("api", "secretary", "projector")
JAIL = (f'(version 1)(allow default)(deny file-write* (subpath "{Path.home()}"))'
        '(deny network-outbound)(allow network-outbound (remote unix-socket) (remote ip "localhost:*"))'
        + "".join(f'(deny network-outbound (remote ip "localhost:{p}"))' for p in (18080, 8090, 8091, 11434, 3030)))
QUICK, SLOW = 20.0, 90.0          # 等一件事最多几秒：一步、整套活做一遍

# 每件活用的提示词（模块:名字）。一件活里有一个问过，就算这件活问过
JOBS = {
    "对话": "prepare prepare:facts answer why",
    "发出去以前再看": "scan words privacy hush kept",
    "判断名字": "name_judge name_look name_know name_use name_level",
    "提醒、跟进": "followup",
    "检查清单": "check check:habits",
    "口述备忘": "",
    "记住的事、学你改的": "fill fill:habits learn",
    "看图描述": "projections.describe:PROMPT",
    "每小时、每天的总结": "projections.summary:HOUR_PROMPT projections.summary:HOUR_MEMO_PROMPT projections.summary:DAY_PROMPT",
    "扫名字": "scan_names",
}
DONE = "办完了没有"                                                  # errand/check.py 的，./do 每一轮末尾问
SAYS = {"./ask": "编的问题：最近忙什么", "./do": "编的一件事：看看那张表"}      # Qwen Code 自己发的，照这句话认
WATCH = "快递取件码 没回的邮件 体检报告 房东的消息 火车票改签 课表调整 水电账单 图书到期 会议改时间 签到提醒 猫粮发货 牙医预约 保险续费 护照进度 停车罚单 健身房停业 合租分摊 校友聚会 花盆浇水 空调清洗 旧书回收 耳机退货 窗帘尺寸 轮胎补气 邻居装修 琴房预定".split()
EVERY = {*JOBS, DONE, *SAYS, "保持加载"}
NAMES = {"扫名字", "判断名字"}                                          # 有东西会发出这台 Mac 才做


def mark(template: str) -> str:
    """提示词里最长的一段固定的字：照它认是哪一个。"""
    return max((x[0] for x in string.Formatter().parse(template)), key=len)


sys.path.insert(0, str(ROOT / "errand"))
TEMPLATES = inference.profile(None).templates
MARKS = {name: (job, mark(TEMPLATES[name] if name in TEMPLATES else getattr(importlib.import_module("local_helper." + name.split(":")[0]), name.split(":")[1])))
         for job, names in JOBS.items() for name in names.split()}
MARKS |= {task: (job, inference.profile(None).prompt[task]) for task, job in
          [("search", "对话"), ("decide", "对话"), ("memo", "口述备忘"), ("infer", "提醒、跟进"), ("errand", "记住的事、学你改的")]}
MARKS |= {n: (DONE, mark(TEMPLATES[n])) for n in ("verify_needs", "verify_item", "verify_report")}


def asked(body: dict) -> tuple[str, str]:
    """一个要模型答的请求是（哪件活，哪个提示词）。"""
    if body.get("max_tokens") == 1:
        return "保持加载", "ping"
    text = text_of(body)
    if "response_format" in body:
        return next(((job, name) for name, (job, m) in MARKS.items() if m in text), ("没认出来", text[-80:]))
    return next(((k, k) for k, x in SAYS.items() if x in text), ("没认出来", text[-80:]))


def filled(s: dict):
    """照 Schema 随便填一份：列表填一项，是不是都答是。"""
    if "enum" in s:
        return s["enum"][0]
    kind = s["type"] if isinstance(s["type"], str) else s["type"][0]
    return {"object": lambda: {k: filled(v) for k, v in s["properties"].items()}, "array": lambda: [filled(s["items"])], "string": lambda: "编的",
            "integer": lambda: 1, "number": lambda: 1, "boolean": lambda: True}[kind]()


def answer(model: str, body: dict):
    if "response_format" not in body:
        return "编的回答：都看过了"
    schema = body["response_format"]["json_schema"]["schema"]
    title = schema.get("title")
    if title == "Decision":
        view = packet(text_of(body))["input"]
        if not view["steps"] and "personal.search" in view["tools"]:
            return call("personal.search", {"keywords": [], "from": None, "to": None})
        return terminal()
    if title == "LocalBatch":
        return {"actions": []}
    if title == "Privacy":
        return ORDINARY
    if title in ("Followups", "FollowupChoice"):
        return {"followups": []}
    if title in ("Memo", "MemoChoice"):
        return {"reminders": []}
    if title == "Search":
        return {"keywords": [], "from": None, "to": None}
    ans = filled(schema)
    if (over := {"privacy": dict.fromkeys(ans, []), "kept": {"told": []},
                 "prepare": {"question": "最近忙什么？", "entities": []}, "prepare:facts": {"question": "最近忙什么？", "entities": [], "facts": []},
                 "answer": {"open": []}, "why": {"is": "没问这些", "n": []}, "check": {"tell": False}, "check:habits": {"tell": False}}.get(asked(body)[1])):
        ans |= over
    return ans


def test_fake_provider_accepts_the_current_request_forms():
    """只用合成的协议包，单独检查模拟服务，不启动 World、模型或终端。"""
    from local_helper.agent import Decision
    from local_helper.contracts import FollowupChoice, LocalBatch, MemoChoice, Privacy, Search

    def respond(contract, steps=()):
        data = dict(input=dict(tools=["personal.search"], steps=steps), attempts=[])
        text = inference.profile(None).prompt["decide"] + "\n" + json.dumps(data)
        form = dict(json_schema=dict(schema=contract.model_json_schema()))
        body = dict(messages=[dict(content=text)], response_format=form)
        if contract is Decision:
            assert asked(body) == ("对话", "decide")
        return contract.model_validate(answer(IN_USE, body))

    search = respond(Decision)
    assert search.name == "personal.search" and Search.model_validate(search.args) == respond(Search)
    assert respond(Decision, [dict(name=search.name, code="ok")]).action == "answer"
    assert respond(LocalBatch).actions == []
    assert respond(MemoChoice).reminders == [] and respond(FollowupChoice).followups == []
    assert not respond(Privacy).private


class Outside(BaseHTTPRequestHandler):
    """云端和向量模型：都不是本机模型，另起一个，不混进 basalt 的记录里。"""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path.endswith("/embeddings"):
            texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
            out = json.dumps({"data": [{"index": i, "embedding": [1.0] + [0.0] * 1023} for i, _ in enumerate(texts)]}).encode()
        else:
            out = b"".join(f"data: {json.dumps({'choices': [{'index': 0, 'delta': d, 'finish_reason': f}]}, ensure_ascii=False)}\n\n".encode()
                           for d, f in (({"content": "云端编的回答。"}, None), ({}, "stop"))) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a) -> None:
        pass


def free_port() -> int:
    """不在系统随手分的那一段（49152 以上）里：那一段随时会被别的程序拿走，连一个没人听的口还可能连到自己。"""
    for port in random.sample(range(20000, 45000), 50):
        try:
            with socket.create_server(("127.0.0.1", port)):
                return port
        except OSError:
            continue
    raise OSError("找不到空着的口")


def words(raw: bytes) -> str:
    """终端里来的字，去掉颜色、挪光标这些控制符。"""
    return re.sub(r"\x1b\[[0-9;?<>=]*[a-zA-Z]|\x1b\][^\x07]*\x07", "", raw.decode(errors="replace"))


def until(what: str, cond, timeout: float = QUICK):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := cond():
            return v
        time.sleep(0.05)
    pytest.fail(f"{timeout:.0f} 秒里没等到：{what}")


class World:
    """一台假的 Mac：项目的拷贝、家目录、库、模型服务。"""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.repo, self.home, self.choice = self.tmp / "repo", self.tmp / "home", self.tmp / "repo/data/model-choice.json"
        self.outside = ThreadingHTTPServer(("127.0.0.1", 0), Outside)
        threading.Thread(target=self.outside.serve_forever, daemon=True).start()
        self.basalt, self.ps, self.n = Basalt(answer, loaded=OTHER, port=free_port()), {}, 0
        self.ports = {"8090": free_port(), "8091": free_port()}
        self._database()
        self._project()
        self._home()
        self.paired: Client | None = None
        app = create_app(self.s, embedder=None)                        # 收件：编的记录从这里进总账，和采集器走的是同一段
        assert (r := self.helper("project")).returncode == 0, r.stderr        # 投影器都起过一次：以后再起，不会清空重放
        self.inbox, self.ctx = Api(token=self.tokens["write"], http=TestClient(app)), dataclasses.replace(app.state.ctx, vision=None)

    def _database(self) -> None:
        testdb.reset(testdb.DSN)
        migrate(testdb.DSN)
        testdb.approve(testdb.DSN, self.basalt.url, f"http://127.0.0.1:{self.outside.server_port}/v1")
        self.pool = make_pool(testdb.DSN, max_size=4)
        with self.pool.connection() as conn, conn.transaction():
            dev = auth.create_device(conn, "编的设备", "server")
            self.tokens = {k: auth.create_token(conn, dev, [k]) for k in ("write", "read", "chat")}

    def _project(self) -> None:
        self.repo.mkdir()
        for name in ("ask", "do", "errand", ".qwen", "qwen-mcp.json", "launchd", "local_helper", "collectors", ".env.example"):
            put = shutil.copytree if (ROOT / name).is_dir() else shutil.copy
            put(ROOT / name, self.repo / name, **({"ignore": shutil.ignore_patterns("__pycache__")} if put is shutil.copytree else {}))
        (self.repo / ".venv").symlink_to(ROOT / ".venv")
        for d in ("data/archive", "data/logs", "docs"):
            (self.repo / d).mkdir(parents=True)
        (self.repo / "data/secretary").mkdir(mode=0o700)               # 目录已有：入口不跑 tmutil
        at = self.basalt.url.removeprefix("http://").removesuffix("/v1")
        for f in (self.repo / ".env.example", *self.repo.glob("**/.qwen/settings.json")):      # 正式的模型地址换成假的
            f.write_text(f.read_text().replace("127.0.0.1:18080", at))
        out = f"http://127.0.0.1:{self.outside.server_port}/v1"
        mine = {"LOCAL_HELPER_DSN": testdb.DSN, "LOCAL_HELPER_EMBED_URL": out, "LOCAL_HELPER_CLOUD_URL": out, "LOCAL_HELPER_CLOUD_MODEL": "fake-cloud",
                "LOCAL_HELPER_CLOUD_KEY": "fake-key", "LOCAL_HELPER_URL": f"http://127.0.0.1:{self.ports['8090']}", "LOCAL_HELPER_TOKEN": self.tokens["write"],
                "LOCAL_HELPER_READ_TOKEN": self.tokens["read"], "LOCAL_HELPER_CHAT_TOKEN": self.tokens["chat"], "LOCAL_HELPER_PROACTIVE_HOURS": "0-24",
                "LOCAL_HELPER_SECRETARY_LOCAL_URL": f"http://127.0.0.1:{self.ports['8091']}/lh", "LOCAL_HELPER_PAIR_SOCKET": str(self.tmp / "pair.sock")}
        kept = [x for x in (self.repo / ".env.example").read_text().splitlines() if x.split("=")[0] not in mine]
        (self.repo / ".env").write_text("\n".join([*kept, *(f"{k}={v}" for k, v in mine.items())]) + "\n")
        env = dotenv_values(self.repo / ".env")
        assert env["LOCAL_HELPER_DSN"] == testdb.DSN and env["LOCAL_HELPER_VISION_URL"] == self.basalt.url      # 不是测试库、不是假的模型：一个程序都不起
        assert "5432/local_helper\n" not in (self.repo / ".env").read_text()
        self.s = dataclasses.replace(Settings.from_env(env), **{f: str(self.repo / (env.get(k) or d)) for k, (f, d) in PATHS.items() if env.get(k) or d})
        (self.repo / "docs/词典.md").write_text("# 词典\n\n## 人物\n\n- 陆之遥\n")

    def _home(self) -> None:
        """Qwen Code 的家：设置处处写 Qwen；用和用户那边同一个版本，只链过去读，它要写的都写在这里。"""
        q, real = self.home / ".qwen", Path.home() / ".qwen"
        q.mkdir(parents=True)
        side = ("fastModel", "visionModel", "compactionModel", "advisorModel", "imageModel", "voiceModel", "modelFallbacks")
        (q / "settings.json").write_text(json.dumps({
            "$version": 4, "security": {"auth": {"selectedType": "openai"}}, "env": {"SOME_KEY": "x"}, "model": {"name": OTHER}, **dict.fromkeys(side, OTHER),
            "agents": {"builtin": {"exploreModel": OTHER}}, "general": {"enableAutoUpdate": False}, "privacy": {"usageStatisticsEnabled": False},
            "modelProviders": {"openai": [{"id": m, "name": m, "baseUrl": self.basalt.url, "envKey": "SOME_KEY", "capabilities": {"vision": True}} for m in MODELS]}}))
        for active in real.glob("updates/npm/*/active.json"):
            d, version = q / "updates/npm" / active.parent.name, json.loads(active.read_text())["version"]
            (d / "versions").mkdir(parents=True)
            shutil.copy(active, d)
            (d / "versions" / version).symlink_to(active.parent / "versions" / version)
        mods, dist = q / "browser-use/node_modules", q / "browser-use/node_modules/@qwen-code/browser-use/dist"      # ./do 的浏览器：顶替的，这里一个网页都不开
        dist.mkdir(parents=True)
        for name in ("@modelcontextprotocol", "zod"):
            (mods / name).symlink_to(real / "browser-use/node_modules" / name)
        (dist / "coreBundle.js").symlink_to(real / "browser-use/node_modules/playwright-core/lib/coreBundle.js")
        (dist.parent / "package.json").write_text('{"type": "module"}')
        shutil.copy(ROOT / "tests/errand_webview/browser-use.mjs", dist / "index.js")

    # ───────────── 起程序 ─────────────

    def env(self, **more: str) -> dict:
        """登录时 launchd 给的几样，加上拷贝的那份代码在前面（.venv 里装的是主目录的）。"""
        return {"HOME": str(self.home), "TMPDIR": str(self.tmp), "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONPATH": str(self.repo), **more}

    def terminal(self, **more: str) -> dict:
        return self.env(PATH=f"{Path(shutil.which('qwen') or '/nowhere/qwen').parent}:/opt/homebrew/bin:/usr/bin:/bin", TERM="xterm-256color", **more)

    def start(self, *names: str) -> None:
        for name in names or PROGRAMS:
            job = plistlib.loads((self.repo / f"launchd/local-helper.{name}.plist").read_text().replace("@REPO@", str(self.repo)).encode())
            args = [str(self.ports.get(a, a)) for a in job["ProgramArguments"]]
            with open(job["StandardOutPath"], "a") as log:
                self.ps[name] = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", JAIL, *args], cwd=job["WorkingDirectory"], env=self.env(**job["EnvironmentVariables"]),
                                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        for name, port in (("api", "8090"), ("secretary", "8091")):
            if name in self.ps:
                until(f"{name} 起来：{self.log(name)[-600:]}", lambda: self.listens(name, self.ports[port]), 40)

    def listens(self, name: str, port: int) -> bool:
        if self.ps[name].poll() is not None:                             # 自己退出了（上一个还占着库）：launchd 会再拉起来
            self.start(name)
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", port)) == 0

    def kill(self) -> None:
        """断电、注销：谁都来不及收尾。"""
        for p in self.ps.values():
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        self.ps = {}

    def log(self, name: str) -> str:
        f = self.repo / f"data/logs/{name}.log"
        return f.read_text(errors="replace") if f.exists() else ""

    def run(self, *cmd: str, timeout: float = SLOW, cwd: Path | None = None, **more: str) -> subprocess.CompletedProcess:
        """在终端里跑一条命令。"""
        return subprocess.run(["/usr/bin/sandbox-exec", "-p", JAIL, *cmd], cwd=cwd or self.repo, env=self.terminal(**more), stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)

    def helper(self, *args: str, **more: str) -> subprocess.CompletedProcess:
        """local-helper …：和用户在终端里一样，先读进 .env。"""
        return self.run(".venv/bin/python", "-m", "dotenv", "-f", ".env", "run", "--", ".venv/bin/python", "-m", "local_helper.cli", *args, **more)

    def use(self, name: str) -> None:
        r = self.run(".venv/bin/python", "-m", "local_helper.cli", "model", "use", name)
        assert r.returncode == 0, r.stdout + r.stderr

    def do(self, **more: str) -> tuple[int, str]:
        """在伪终端里跑 ./do：批准钩子，一轮说完了照他平常那样 /quit。起不来的自己退出。返回（退出码，屏幕上的字）。"""
        fd, tty = pty.openpty()
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 200, 0, 0))
        p = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", JAIL, "./do", SAYS["./do"]], cwd=self.repo, env=self.terminal(**more), stdin=tty, stdout=tty, stderr=tty,
                             start_new_session=True)
        os.close(tty)
        raw, screen, end = b"", "", time.monotonic() + SLOW
        keys = {"1. ": b"1\r", "Stop says": b"/quit\r"}                    # 屏幕上看到什么，按什么，各按一次。钩子批准过了就不再问
        try:
            while time.monotonic() < end:
                if select.select([fd], [], [], 0.1)[0]:
                    if not (got := os.read(fd, 65536)):                  # 退出了
                        return p.wait(QUICK), screen
                    raw += got
                    screen = words(raw)
                for x in [x for x in keys if x in screen]:
                    os.write(fd, keys.pop(x))
            pytest.fail(f"./do {SLOW:.0f} 秒没走完：{screen[-1500:]}")
        finally:
            if p.poll() is None:                                         # 关了终端窗口
                os.killpg(p.pid, signal.SIGKILL)
            os.close(fd)                                                 # 先关：没人读的输出还在里面，进程退不完
            p.wait()

    # ───────────── 活 ─────────────

    def scalar(self, sql: str, *args):
        with self.pool.connection() as conn:
            row = conn.execute(sql, args or None).fetchone()
            return row and next(iter(row.values()))

    def seed(self) -> None:
        """给后台一批没做过的活：过去某一天的几段屏幕、一条转好了的口述备忘、一条笔记、一个没判过的名字、一句还没看过的记住的事。程序都停着的时候叫。"""
        self.n += 1
        n, t = self.n, (datetime.now(timezone.utc) - timedelta(days=2 + self.n)).replace(hour=10, minute=0, second=0, microsecond=0)
        ms = lambda minutes: int((t + timedelta(minutes=minutes)).timestamp() * 1000)                              # noqa: E731
        name = f"青栎{'一二三四五六七八九十甲乙丙丁金木水火土风云雨山田禾竹梅兰'[n]}社"        # 读音都不一样：一样的，判出后一个，前一个那天的总结要重做（homophones.py）
        frames = [{"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_3-{ms(m)}", "t_event_ms": ms(m), "tz_offset_min": 0, "payload": {
            "app": app, "window": f"编的窗口{n}", "url": None, "text": f"{name}编的周报第 {n} 份，第 {m} 分钟", "text_source": "accessibility", "display": "monitor_3",
            "trigger": "idle", "screenpipe_frame_id": n * 100 + m, "width": None, "height": None}} for m, app in ((0, "Notes"), (1, "Notes"), (20, "Safari"), (21, "Safari"))]
        memo = {"source": "iphone:voice", "kind": "voice.memo", "ext_id": str(uuid.uuid4()), "t_event_ms": ms(5), "t_event_end_ms": ms(6), "tz_offset_min": 0,
                "payload": {"duration_s": 60, "stop": "user"}}
        self.inbox.upload([*frames, memo, {"source": "iphone:notes", "kind": "note", "ext_id": f"n{n}", "t_event_ms": ms(8), "payload": {"text": f"编的笔记{n}：{name}的表交了"}}])
        run_all(self.pool, self.ctx, [p for p in REGISTRY if p.name == "voice_transcripts"])          # 录音不真转：看过这条备忘以后，直接写上转好的字
        with self.pool.connection() as conn:
            seq, src = conn.execute("SELECT seq, source_id FROM records WHERE kind = 'voice.memo' AND ext_id = %s", (memo["ext_id"],)).fetchone().values()
            conn.execute("INSERT INTO voice_transcripts (record_seq, source_id, ext_id, t_event, audio_sha256, segments, text, model, audio_s, took_ms, transcribed_at)"
                         " VALUES (%s, %s, %s, %s, 'x', %s, %s, 'm', 60, 1, now())",
                         (seq, src, memo["ext_id"], t + timedelta(minutes=5), Jsonb([{"start": 1, "end": 5, "text": f"明天去{name}拿材料"}]), f"明天去{name}拿材料"))
            touch(conn, ("search", "screen_summaries", "name_scan"), src, t)
            for i in range(2):                                           # 屏幕描述里认出过两次：入口一起来就要判它
                conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, entities, model, prompt, image_width, image_seqs, took_ms)"
                             " VALUES ('mac:screen', %s, '{1}', %s, now(), %s, 'm', 'p', 1920, '{}', 0)", (f"编的-{n}-{i}", t - timedelta(days=100 + i), [name]))
        me, head = self.repo / "docs/关于我.md", "# 关于我\n\n## 工作\n\n"
        me.write_text((me.read_text() if me.exists() else head).replace("## 工作\n\n", f"## 工作\n\n- 在{name}上班\n", 1))
        (self.repo / "docs/检查清单.md").write_text(f"# 检查清单\n\n## 清单\n\n- 每天：{WATCH[n]}\n")      # 每次换一件不像的：改几个字的算同一件，今天看过了

    def written(self) -> dict:
        """常驻服务问了模型以后会写的东西：总账里几条（心跳的留底、从「关于我」读回的几行不问模型，不算），描述、总结、扫过的行、筛过的备忘、出过的错。"""
        return {t: self.scalar(f"SELECT count(*) FROM {q}") for t, q in {
            "总账": "records WHERE kind NOT LIKE 'audit.%' AND NOT (kind = 'chat.fact' AND payload->'cause'->>'by' = 'file')", "描述": "screen_descriptions",
            "总结": "screen_summaries", "扫过的行": "name_lines WHERE names IS NOT NULL", "出错": "projection_errors", "后台活的错": "projections WHERE state->>'error' IS NOT NULL", "备忘": "memo_screens"}.items()}

    def login(self) -> None:
        """登录：三个常驻服务都起来。入口最后起：判断名字的循环看到加载着的不是在用的那个，要过一分钟才再看，等投影器先把它叫起来。"""
        n = len(self.basalt.asked)
        self.start("api", "projector")
        until("投影器问过一次", lambda: len(self.basalt.asked) > n)
        self.start("secretary")

    def again(self) -> int:
        """断电，再登录：服务加载着的又是另一个型号，后台又有一批没做的活。返回登录以前来过几个请求。"""
        self.kill()
        self.seed()
        self.basalt.loaded, since = OTHER, len(self.basalt.named)
        self.basalt.answering.set()
        self.login()
        return since

    def phone(self) -> Client:
        """配对好的一台手机（第一次叫的时候配）。"""
        if not self.paired:
            c = Client.from_invite(json.dumps(cli.pair(self.pool, self.s, out=io.StringIO()), ensure_ascii=False), platform="ios")
            c.pair("编的 iPhone")
            c.hello()
            self.paired = c
        return self.paired

    def say(self, text: str = "今天下午去交表，明天早上九点提醒我带伞") -> dict:
        """在 App 里说一句，等到这一轮的结尾。入口报错、断了的也算一种结尾（broke）。"""
        try:
            return follow(self.phone().send(str(uuid.uuid4()), str(uuid.uuid4()), text))["end"]
        except (ApiError, httpx.HTTPError) as e:
            return {"type": "broke", "detail": f"{type(e).__name__}：{e}"}

    def seen(self, since: int) -> dict[str, set[str]]:
        """从第 since 个请求起，哪几件活问过，各用了哪几个提示词。"""
        out: dict[str, set[str]] = {}
        for x in self.basalt.named[since:]:
            if x.path == "/v1/chat/completions":
                job, name = asked(json.loads(x.raw))
                out.setdefault(job, set()).add(name)
        return out

    def wrong(self, active: str, since: int) -> list[tuple[str, str | None]]:
        """从第 since 个请求起，写的不是 active 的（没写型号的也算：服务会拿它平常的那个答）。"""
        other = [m for m in MODELS if m != active]
        return [(x.path, x.model) for x in self.basalt.named[since:] if (x.raw and x.model != active) or any(m in x.path for m in other)]

    def together(self, *more: tuple[str, Callable], programs: bool = True) -> dict[str, tuple[int | str, str]]:
        """同时：在 App 里说一句，加上 more；programs：再加上终端里的那几样。返回每一样的（怎么结束的，说了什么）：办成的是 done、0。"""
        self.phone()
        jobs = [("App 里的一轮", self.say), *more]
        if programs:
            jobs.append(("local-helper ask", lambda: self.helper("ask", "编的问题")))
            jobs += [("./ask", lambda: self.run("./ask", SAYS["./ask"])), ("./do", self.do)] * QWEN_CODE
        with ThreadPoolExecutor() as pool:
            got = {k: x.result() for k, x in [(k, pool.submit(f)) for k, f in jobs]}
        return {k: (x["type"], json.dumps(x, ensure_ascii=False)) if isinstance(x, dict) else x if isinstance(x, tuple) else (x.returncode, x.stdout + x.stderr)
                for k, x in got.items()}

    def everything(self, active: str, since: int, *, but: set[str] = frozenset()) -> dict[str, set[str]]:
        """把每件活（but 里的不算）都做一遍，等到每件都问过；每一个请求写的都是 active。返回问过哪几个提示词。"""
        got = self.together(("只在本机答的一轮", lambda: self.say("这个别往外发：我最近在忙什么")), ("心跳", lambda: self.helper("secretary", "beat")))
        bad = {k: said[-900:] for k, (end, said) in got.items() if end not in (0, "done")}
        every, end = EVERY - but - (set() if QWEN_CODE else {DONE, *SAYS}), time.monotonic() + (0 if bad else SLOW)
        while (idle := every - set(self.seen(since))) and time.monotonic() < end:
            time.sleep(0.05)
        wrong, seen = self.wrong(active, since), self.seen(since)
        assert (len(wrong), sorted(idle), seen.get("没认出来"), bad) == (0, [], None, {}), f"写着别的型号的请求 {len(wrong)} 个：{sorted(set(wrong), key=str)}"
        return seen

    def nothing(self, since: int, *, programs: bool) -> None:
        """选的型号读不懂：每一处都试过、都没办成、都说了怎么办；模型服务一个请求都没收到，连看状态的都没有。programs：终端里的、后台的也看。"""
        named = lambda: [(x.path, x.model) for x in self.basalt.named[since:]]                                    # noqa: E731
        got = self.together(programs=programs)
        assert (len(named()), named()) == (0, []), got
        if programs:
            until("投影器说怎么办（local-helper status 里看得到）", lambda: self.scalar(
                "SELECT 1 FROM projections WHERE name = 'screen_descriptions' AND state->>'error' LIKE '%local-helper model use%'"))
            assert named() == []
        assert not {k: x for k, x in got.items() if x[0] in ("done", "broke", 0) or "local-helper model use" not in x[1]}
        assert self.ps["secretary"].poll() is None                      # 说一声就好，不许整个退出


QWEN_CODE = shutil.which("qwen") is not None
QWEN_ONLY = pytest.mark.skipif(not QWEN_CODE, reason="没装 Qwen Code")


@pytest.fixture(scope="module")
def world():
    with tempfile.TemporaryDirectory(prefix="lh") as tmp:                  # 名字要短：套接字的路径最长 104 个字节
        w = World(Path(tmp).resolve())
        yield w
        w.kill()
        w.pool.close()


@pytest.fixture()
def w(world):
    """一项一项接着用同一台：程序停着、没有选过型号、模型服务好好的（加载着另一个型号，平常也用它），后台有一批没做的活。"""
    world.kill()
    world.choice.unlink(missing_ok=True)
    world.basalt.refuse, world.basalt.missing, world.basalt.loaded, world.basalt.named = None, (), OTHER, []
    world.basalt.answering.set()
    world.seed()
    yield world
    world.basalt.answering.set()
    for name in PROGRAMS:                                                 # 没过的，跟着打出来
        print(f"── {name}.log\n{world.log(name)[-2000:]}")


OLD = {"单独定过几件活": {"default": IN_USE, "jobs": {j: OTHER for j in ("answer", "errand", "judge", "check", "memory", "remind", "privacy", "describe", "summary", "scan")}},
       "平常用的是另一个": {"default": OTHER, "jobs": {}}, "一件都没定过": {"default": None, "jobs": {}}}
BROKEN = {"空的": "", "写到一半": '{"model": "mist', "不是 JSON": "mistral-5-nano\n", "空对象": "{}", "是列表": f'["{IN_USE}"]', "型号不是字": '{"model": 5}', "型号是空的": '{"model": ""}',
          "是 null": '{"model": null}', "多了一样": json.dumps({"model": IN_USE, "jobs": {"describe": OTHER}}), **{k: json.dumps(x) for k, x in OLD.items()}}


def test_first_start_and_a_restart(w, capsys):
    """第一次装上：没有选过，用 .env 里的那个。做到一半断电、再登录：还是它。服务加载着别的、平常用别的，都不跟着。"""
    w.login()
    seen = w.everything(IN_USE, 0)
    with capsys.disabled():
        print("\n每件活问过的提示词：\n" + "\n".join(f"  {job}：{'、'.join(sorted(names))}" for job, names in sorted(seen.items())))
    w.kill()
    w.basalt.loaded, since = OTHER, len(w.basalt.named)
    w.basalt.answering.clear()
    w.start()
    until("正在问的时候", lambda: w.basalt.running)
    w.again()                                                             # 问到一半断的
    w.everything(IN_USE, since)


def test_no_names_are_looked_for_while_nothing_is_sent_out(w):
    """云端的 key、agy 都没配：找名字、判断名字一个请求都不发，别的活照做，问的都是在用的那个。填上 key、重启：攒着的接着找、接着判。"""
    env = w.repo / ".env"
    keyed = env.read_text()
    env.write_text("".join(x for x in keyed.splitlines(True) if not x.startswith("LOCAL_HELPER_CLOUD_KEY=")))
    try:
        w.login()
        w.everything(IN_USE, 0, but=NAMES)
        until("后台没有别的活了", lambda: w.scalar("SELECT state->>'note' FROM projections WHERE name = 'screen_descriptions'") == "没有要做的", SLOW)
    finally:
        env.write_text(keyed)
    assert not NAMES & set(w.seen(0)) and w.scalar("SELECT count(*) FROM name_lines WHERE scanned_at IS NULL")
    w.kill()
    w.login()
    until("攒着的接着找、接着判", lambda: NAMES <= set(w.seen(0)), SLOW)
    assert w.wrong(IN_USE, 0) == []


def test_the_choice_is_deleted(w):
    """选过以后文件没了（清掉设置，回到开头）：正在跑的、重启以后，都用 .env 里的那个。"""
    w.use(IN_USE)
    assert json.loads(w.choice.read_text()) == {"model": IN_USE}
    w.start()
    assert w.say()["type"] == "done"
    w.choice.unlink()
    since = len(w.basalt.named)
    assert w.say()["type"] == "done"
    w.everything(IN_USE, w.again())
    assert w.wrong(IN_USE, since) == []


@pytest.mark.parametrize("how", ["单独定过几件活", "写到一半"])
def test_a_choice_that_cannot_be_read_at_start(w, how):
    """留着以前的文件、断电时写了一半，再登录：一个请求都不发，每一处都说怎么弄好。照它说的重新选，不用重启就接着做。"""
    w.choice.write_text(BROKEN[how])
    since = len(w.basalt.named)
    w.start()
    w.nothing(since, programs=True)
    r = w.helper("model")                                                 # 用来看、用来换的命令自己：说得出怎么了。看有哪几个型号可以，不提哪一个
    assert "local-helper model use" in r.stdout + r.stderr and not [x for x in w.basalt.named[since:] if x.raw or x.path != "/v1/models"]
    since = len(w.basalt.named)                                           # 在换以前数：投影器 5 秒一试，命令还没回来它就可能接着做了
    w.use(IN_USE)
    assert w.say()["type"] == "done"
    until("投影器接着做", lambda: "看图描述" in w.seen(since), SLOW)
    assert w.wrong(IN_USE, 0) == []


def test_a_choice_that_breaks_while_running(w):
    """跑着的时候文件变得读不懂，不管怎么个不懂法：从那一刻起一个请求都不发，不拿以前读到的接着用。"""
    w.use(IN_USE)
    w.start("api", "secretary")
    assert w.say()["type"] == "done"
    until("手上的都做完", lambda: not w.basalt.running and not w.basalt.queued)
    for how, text in BROKEN.items():
        w.choice.write_text(text)
        since = len(w.basalt.named)
        try:
            w.nothing(since, programs=False)
        except AssertionError as e:
            raise AssertionError(f"{how}：{e}") from None
    assert w.wrong(IN_USE, 0) == []


def test_switching_by_command_and_back(w):
    """只有这条命令会换。跑着的不用重启：命令一回来，新发的请求全是新的那个，正在答的那一轮剩下的几步也是；重启以后还是它。换回来也一样。没有的型号不收，什么都不变。"""
    for old, new in ((IN_USE, OTHER), (OTHER, IN_USE)):
        w.use(old)
        w.again()
        w.phone()
        until("手上的做完", lambda: "看图描述" in w.seen(0) and not w.basalt.running and not w.basalt.queued)
        w.basalt.answering.clear()                                       # 一轮的头一步在服务那边等着的时候换
        since = len(w.basalt.named)
        with ThreadPoolExecutor() as pool:
            turn = pool.submit(w.say)
            try:
                until("一轮问出去了", lambda: "发出去以前再看" in w.seen(since))
                r = w.run(".venv/bin/python", "-m", "local_helper.cli", "model", "use", "编的没有的型号")
                assert r.returncode != 0 and w.wrong(old, since) == []
                w.use(new)
                since = len(w.basalt.named)
            finally:
                w.basalt.answering.set()
            assert turn.result()["type"] == "done"
        assert "对话" in w.seen(since) and w.wrong(new, since) == []
        w.everything(new, w.again())
        assert w.wrong(new, since) == []


def test_the_server_refuses_or_goes_away(w):
    """服务不收、没有我们的型号、关了，再回来：都不换成别的型号，好了自己接着做。以前给 Qwen Code 写过的设置（写着 Qwen）留在那儿，也不拿来用。"""
    stale = w.repo / "data/qwen-code.json"
    w.start("api", "secretary")
    w.phone()                                                             # 后台那批活留着：投影器在服务关着的时候才起
    for how in ("回 503", "回 429", "回 404", "没有我们的型号", "关了"):
        stale.write_text(json.dumps({"model": {"name": OTHER}, "modelProviders": {"openai": [{"id": OTHER, "name": OTHER, "baseUrl": w.basalt.url, "envKey": "SOME_KEY"}]}}))
        old = w.basalt
        if how == "关了":
            old.shutdown()
            old.server_close()
        elif how == "没有我们的型号":
            old.missing = (IN_USE,)
        else:
            old.refuse = int(how.split()[1])
        got = w.together()
        assert got.pop("App 里的一轮")[0] == "error" and not {k: x for k, x in got.items() if x[0] == 0}, how
        if how == "关了":
            w.start("projector")                                          # 服务关着的时候起来的，等它回来也自己接着做
            until("投影器说连不上", lambda: w.scalar("SELECT state->>'error' FROM projections WHERE name = 'screen_descriptions'"))
            w.basalt = Basalt(answer, loaded=OTHER, port=old.server_address[1])
            w.basalt.named = old.named
        old.refuse, old.missing = None, ()
        assert w.say()["type"] == "done", how
        assert w.wrong(IN_USE, 0) == [], how
    until("投影器自己接着做", lambda: "看图描述" in w.seen(0), SLOW)
    w.everything(IN_USE, w.again())
    assert w.wrong(IN_USE, 0) == []


def test_an_old_env_in_the_terminal(w):
    """终端里以前读进过整个 .env，那时写的是另一个型号，也没有选过型号：命令行里自己问模型的两个（preview、retry），用的还是 .env 现在写的那个。"""
    old = {k: v for k, v in dotenv_values(w.repo / ".env").items() if v} | {"LOCAL_HELPER_VISION_MODEL": OTHER}
    w.start("api", "projector")
    until("描述过一段", lambda: w.scalar("SELECT 1 FROM screen_descriptions WHERE prompt <> 'p' AND error IS NULL"), SLOW)
    w.kill()
    with w.pool.connection() as conn:                                     # 有一段没做成的，等他重做
        conn.execute("WITH d AS (UPDATE screen_descriptions SET error = '编的错', what = NULL WHERE prompt <> 'p' AND error IS NULL RETURNING frame_seqs)"
                     " INSERT INTO projection_errors (name, record_seq, error) SELECT 'screen_descriptions', frame_seqs[1], '编的错' FROM d")
    since = len(w.basalt.named)
    for args, job in ((("preview", "编的问题"), "对话"), (("retry", "screen_descriptions"), "看图描述")):
        at, r = len(w.basalt.named), w.run(".venv/bin/python", "-m", "local_helper.cli", *args, **old)
        assert r.returncode == 0 and job in w.seen(at), r.stdout[-500:] + r.stderr[-1500:]
    assert w.wrong(IN_USE, since) == []


@QWEN_ONLY
@pytest.mark.parametrize("what", ["./ask", "./do"])
def test_no_switch_while_a_window_is_open(w, what):
    """开着的 ./ask、./do 从头到尾用一个型号：开着的时候换不了，说为什么；定成同一个可以。关了（自己退出、关掉终端窗口）就能换。"""
    w.use(IN_USE)
    w.start("api")
    use = lambda name: w.run(".venv/bin/python", "-m", "local_helper.cli", "model", "use", name)      # noqa: E731
    fd, tty = pty.openpty()
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 200, 0, 0))
    w.basalt.answering.clear()                                            # 一轮停在模型那儿：窗口开着
    p = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", JAIL, what, *([SAYS[what]] if what == "./do" else ["-i", SAYS[what]])], cwd=w.repo, env=w.terminal(), stdin=tty, stdout=tty,
                         stderr=tty, start_new_session=True)
    os.close(tty)
    try:
        nods, end = [b"1\r"], time.monotonic() + SLOW
        raw = b""
        while what not in w.seen(0) and time.monotonic() < end:
            if select.select([fd], [], [], 0.1)[0]:
                raw += os.read(fd, 65536)
            if nods and "1. " in words(raw):                            # ./do 头一次问要不要批准钩子
                os.write(fd, nods.pop())
        assert what in w.seen(0), words(raw)[-1500:]
        r = use(OTHER)
        assert r.returncode == 1 and "/quit" in r.stderr and json.loads(w.choice.read_text()) == {"model": IN_USE}
        assert use(IN_USE).returncode == 0
    finally:                                                              # 关了终端窗口
        os.killpg(p.pid, signal.SIGKILL)
        os.close(fd)                                                      # 先关：没人读的输出还在里面，进程退不完
        p.wait()
    until("关了就能换", lambda: use(OTHER).returncode == 0)
    assert w.wrong(IN_USE, 0) == []


@QWEN_ONLY
def test_leftovers_in_the_terminal(w):
    """终端里留着以前设的变量，接着上一次用另一个型号说的对话，命令后面写上另一个型号，在这两个文件夹里直接起 qwen：用在用的那个，要么就不起。"""
    w.start("api", "secretary")
    old = {k: OTHER for k in ("LOCAL_HELPER_VISION_MODEL", "ERRAND_MODEL", "OPENAI_MODEL", "QWEN_MODEL", "QWEN_CODE_MODEL")}
    before = w.tmp / "before.json"
    before.write_text(json.dumps({"$version": 4, "env": {"SOME_KEY": "x"}, "model": {"name": OTHER}, "modelProviders": {"openai": [
        {"id": OTHER, "name": OTHER, "baseUrl": w.basalt.url, "envKey": "SOME_KEY"}]}}))
    w.run("qwen", "-m", OTHER, "-p", SAYS["./ask"], QWEN_CODE_SYSTEM_SETTINGS_PATH=str(before))            # 以前的一次对话，那时用的是另一个型号
    assert w.wrong(IN_USE, 0)
    got = {}
    for what, run in {"./ask，环境里写着另一个型号": lambda: w.run("./ask", SAYS["./ask"], **old).returncode,
                      "./ask --continue，接着用另一个型号说的那次": lambda: w.run("./ask", "--continue", SAYS["./ask"]).returncode,
                      "./do，环境里写着另一个型号": lambda: w.do(**old)[0],
                      "./ask -m 另一个型号": lambda: w.run("./ask", "-m", OTHER, SAYS["./ask"]).returncode,
                      "qwen，在项目里": lambda: w.run("qwen", "-p", SAYS["./ask"]).returncode,
                      "qwen，在 errand 里": lambda: w.run("qwen", "-p", SAYS["./ask"], cwd=w.repo / "errand").returncode,
                      "qwen，在项目里，环境里写着另一个型号": lambda: w.run("qwen", "-p", SAYS["./ask"], **old).returncode}.items():
        since = len(w.basalt.named)
        code = run()
        got[what] = "写着别的型号" if w.wrong(IN_USE, since) else "用的是在用的那个" if set(w.seen(since)) & set(SAYS) else "没起" if code else "起了，什么都没问"
    first = list(got)[:3]
    assert [got[k] for k in first] == ["用的是在用的那个"] * 3 and set(got.values()) <= {"用的是在用的那个", "没起"}, got


def test_a_server_that_only_holds(w):
    """顶在服务位置上、只收不答的那一个（python tests/basalt.py 端口）：三个常驻服务照常起、照常问，一样都没写出来，也没有人听说模型断了。
    先停服务、再停它，换上真的，活都还在。"""
    port, said = w.basalt.server_address[1], w.tmp / "held.txt"
    w.basalt.shutdown()
    w.basalt.server_close()
    before, logs = w.written(), {name: len(w.log(name)) for name in PROGRAMS}
    with said.open("w") as out:
        p = subprocess.Popen([sys.executable, str(ROOT / "tests/basalt.py"), str(port)], stdout=out, stderr=out)
        try:
            until("它起来", lambda: "收着" in said.read_text())
            w.start()
            until("投影器、入口都问过", lambda: said.read_text().count(IN_USE) >= 2, SLOW)      # 投影器停在它头一个请求上，第二个是入口的
            assert w.written() == before
            assert not re.findall(".*(?:用不了|连不上|出错).*", "".join(w.log(name)[n:] for name, n in logs.items()))
            w.kill()
            assert w.written() == before
        finally:
            p.send_signal(signal.SIGINT)
            p.wait(10)
    heard = said.read_text().splitlines()                                 # 头一行说在哪儿，末一行数数；中间只有几点、什么路径、哪个型号
    assert all(re.fullmatch(rf"\d\d:\d\d:\d\d  (/v1/chat/completions|/tokenize)  {IN_USE}", x) for x in heard[1:-1]) and heard[-1].startswith("一共收了"), heard
    w.basalt = Basalt(answer, loaded=OTHER, port=port)
    w.login()
    until("留着的活接着做", lambda: {"看图描述", "口述备忘", "扫名字"} <= set(w.seen(0)), SLOW)
    assert w.wrong(IN_USE, 0) == []
