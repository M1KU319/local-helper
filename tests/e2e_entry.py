"""秘书 App 联调用的入口：真的入口代码（local_helper/secretary/server.py），单独的库，假的本地模型和云端。资料全是编的。

  python tests/e2e_entry.py                         起：清空并重建库 local_helper_e2e，起假本地模型（8095）、假云端（8094）、
                                                    入口（8092），打出一行配对文字；Ctrl-C 停
  python tests/e2e_entry.py pair                    再要一行配对文字（配对码 15 分钟、一次性）
  python tests/e2e_entry.py remind --in 1m 文字 [-c 对话]
  python tests/e2e_entry.py devices | revoke dev_…  其余照 local-helper secretary …，都指向联调库

- 钥匙、文件库、日记、词典都在 $TMPDIR/local-helper-e2e/，每次起时重建。词典是编的。
- 向量模型用本机的 Ollama：只从 .env 里读 LOCAL_HELPER_EMBED_URL、LOCAL_HELPER_EMBED_MODEL 两行。
- 配对文字里的 url 和 local 都是 http://127.0.0.1:8092/lh。
- 假本地模型：定查什么 → 什么都不查，问题里有“提醒”“叫我”就判断为要提醒；挑资料改写 → 问题原样、认出编的几个名字；
  摘提醒 → 用正则摘“提醒我”后面的事和“明天上午 9 点”“10 分钟后”这类时间；找跟进 → 话里有“面试”就记一条明天上午的；
  到点的跟进 → 没办，问一句；看检查清单 → 不说。检查清单在临时目录里。
- 假云端：OpenAI 格式的流式接口，把发来的问题里的代号写进一段编好的回答，每 0.15 秒吐 5 个字；
  问题里有“慢”字就每 0.8 秒吐一段（测断线、停止）。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ENTRY, CLOUD, LOCAL = 8092, 8094, 8095
DSN = "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_e2e"
TMP = Path(tempfile.gettempdir()) / "local-helper-e2e"
URL = f"http://127.0.0.1:{ENTRY}/lh"
DICTIONARY = """# 词典（联调用，全是编的）

## 你

- 测试用户

## 人物

- 林晓雨 | Lin Xiaoyu
- 周明

## 公司

- 青石科技
"""
NAMES = [("林晓雨", "人物"), ("Lin Xiaoyu", "人物"), ("周明", "人物"), ("青石科技", "公司"), ("杭州", "地点")]


def embed_settings() -> dict[str, str]:
    """.env 里只读向量模型的两行。"""
    out = {}
    for line in (ROOT / ".env").read_text().splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("LOCAL_HELPER_EMBED_URL", "LOCAL_HELPER_EMBED_MODEL"):
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def env() -> dict[str, str]:
    """入口和 local-helper secretary … 都从这些环境变量读设置。"""
    return {
        **embed_settings(),
        "LOCAL_HELPER_DSN": DSN,
        "LOCAL_HELPER_BLOB_DIR": str(TMP / "archive"),
        "LOCAL_HELPER_DIARY_DIR": str(TMP / "总结"),
        "LOCAL_HELPER_DICTIONARY": str(TMP / "词典.md"),
        "LOCAL_HELPER_CHECKLIST": str(TMP / "检查清单.md"),
        "LOCAL_HELPER_SECRETARY_DIR": str(TMP / "secretary"),
        "LOCAL_HELPER_SECRETARY_URL": URL,
        "LOCAL_HELPER_VISION_URL": f"http://127.0.0.1:{LOCAL}/v1",
        "LOCAL_HELPER_VISION_MODEL": "fake-local",
        "LOCAL_HELPER_CLOUD_URL": f"http://127.0.0.1:{CLOUD}/v1",
        "LOCAL_HELPER_CLOUD_MODEL": "fake-cloud",
        "LOCAL_HELPER_CLOUD_KEY": "fake-key-not-real",
    }


os.environ.update(env())

from local_helper.config import Settings  # noqa: E402
from local_helper.db import make_pool, migrate  # noqa: E402
from local_helper.secretary import cli  # noqa: E402


# ───────────── 库和临时目录 ─────────────

def reset() -> None:
    with psycopg.connect("postgresql://local_helper:local_helper@127.0.0.1:5432/postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'local_helper_e2e'").fetchone():
            c.execute("CREATE DATABASE local_helper_e2e OWNER local_helper")
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    migrate(DSN)
    shutil.rmtree(TMP, ignore_errors=True)
    for d in ("archive", "总结"):
        (TMP / d).mkdir(parents=True)
    (TMP / "secretary").mkdir(mode=0o700)          # 目录已有：入口不跑 tmutil（一次要好几秒）
    (TMP / "词典.md").write_text(DICTIONARY)


def pair_line() -> str:
    """生成一个配对码；local 改成联调入口的地址（local-helper secretary pair 写死的是正式的 8091）。"""
    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        invite = cli.pair(pool, s, out=io.StringIO())
    finally:
        pool.close()
    return json.dumps({**invite, "local": URL}, ensure_ascii=False, separators=(",", ":"))


# ───────────── 假的本地模型（8095）─────────────

class Local(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/proxy/status":
            self.reply({"loaded": True, "available_tiers": [{"tier": "original", "model_id": "fake-local"}]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = body["messages"][0]["content"][-1]["text"]
        if "你在帮一个人记下他要你到点提醒的事" in prompt:          # 摘提醒（secretary/asked.py）
            text = prompt.split("他这条消息：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            m = re.search(r"((?:今天|明天|后天|今晚|明早|下周.)?(?:上午|下午|晚上|早上|中午)?\s*[0-9一二三四五六七八九十]+\s*点(?:半)?"
                          r"|[0-9]+\s*分钟后)", text)
            what = re.split(r"提醒我|叫我", text, maxsplit=1)[-1].strip(" ，。,.") or "到点了"
            ans = {"reminders": [{"what": what, "when": m and m.group(1), "repeat": None}]
                   if re.search(r"提醒|叫我", text) else []}
        elif "你在帮一个人留意以后该回头跟进的事" in prompt:        # 找跟进（secretary/followups.py）
            text = prompt.split("他刚说的：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"followups": [{"what": "问他面试怎么样", "when": "明天上午"}] if "面试" in text else []}
        elif "你当时记下，到" in prompt:                             # 到点的跟进
            ans = {"done": False, "message": "上次你说的面试怎么样了？", "alert": "面试怎么样了"}
        elif "替他定时留意一件事" in prompt:                         # 看检查清单（secretary/heartbeat.py）
            ans = {"tell": False, "message": "", "alert": ""}
        elif "定下怎么查" in prompt:
            question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"keywords": [], "from": None, "to": None, "remind": bool(re.search(r"提醒|叫我", question))}
        else:
            question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            materials = ["12 月 9 日 15 点，在邮件里，林晓雨问青石科技的预算表里的人力成本"] if "预算" in question else []
            text = question + "".join(materials)
            ans = {"materials": materials, "question": question,
                   "entities": [{"text": n, "type": t} for n, t in NAMES if n in text]}
        self.reply({"choices": [{"message": {"content": json.dumps(ans, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": len(prompt), "completion_tokens": 40}})

    def reply(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


# ───────────── 假的云端（8094）─────────────

class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        question = body["messages"][-1]["content"]
        codes = re.findall(r"<[^<>\s]{1,8}?[0-9]+>", question)
        person = next((c for c in codes if c.startswith("<人物")), "你的同事")
        company = next((c for c in codes if c.startswith("<公司")), "公司")
        answer = (f"我查了你最近几天的记录：\n\n- **周三下午**你和{person}开过一次会，讨论{company}第二季度的预算。\n"
                  f"- 会后你在改《预算表 v3》，最后一次保存是 **16:42**。\n\n要我把这几件事整理成提醒吗？")
        pace = 0.8 if "慢" in question else 0.15
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for i in range(0, len(answer), 5):            # 代号会被切开：入口要等到 > 再整体换回
                self.event({"choices": [{"index": 0, "delta": {"content": answer[i:i + 5]}}]})
                time.sleep(pace)
            self.event({"choices": [], "usage": {"prompt_tokens": len(json.dumps(body)), "completion_tokens": len(answer)}})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass                                          # 入口停止了这一轮，断开了

    def event(self, obj: dict) -> None:
        self.wfile.write(f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode())
        self.wfile.flush()

    def log_message(self, *args) -> None:
        pass


# ───────────── 起 ─────────────

def serve() -> None:
    import logging

    import uvicorn

    from local_helper.secretary.server import Entrance

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    reset()
    for port, handler in ((LOCAL, Local), (CLOUD, Cloud)):
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    app = Entrance(Settings.from_env())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=ENTRY, lifespan="on", log_level="warning"))

    def announce() -> None:
        while not server.started:
            time.sleep(0.05)
        print(f"联调入口起来了：{URL}（库 local_helper_e2e，临时目录 {TMP}）")
        print("配对文字：")
        print(pair_line(), flush=True)
    threading.Thread(target=announce, daemon=True).start()
    server.run()


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        serve()
    elif args == ["pair"]:
        print(pair_line())
    else:
        sys.exit(cli.main(args))
