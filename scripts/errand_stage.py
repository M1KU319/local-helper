"""几份 ./do 评测共用的台子：真的 Qwen Code（用户平时跑的那一版）、真的本机模型、关卡、browser.mjs、shell.mjs，假的网站、浏览器、钥匙串、弹框。

  stage(tmp, …)   清空测试库、起收件接口、放好假的程序和临时的家目录、关进沙箱、验过一遍。返回 Stage
  Stage.talk(…)   办一件事：起一次 Qwen Code，和它一句一句说，关卡停下来问的照 nod 点头

它现在能跑命令、读任何文件，考的时候跑的是真 shell，所以整个关在沙箱里（errand_eval.sb）：用户目录读不到，只写得了临时文件夹，
只连得到本机的几个口。开考以前在里面试一遍（proven），有一样没关住就不考。
浏览器（不露面的 WKWebView）在沙箱里打不开本机的网页（2026-12-24 试过），它的程序放在外面，里面隔着一个套接字和它说话；它自己也只连得到本机。
家目录是临时的，每办一次换干净的（fresh）；不用他的 ~/.qwen，那一版 Qwen Code 是拷出来的。钥匙串、输密码的框、sudo、open、brew、mdfind 是假的。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import testdb  # noqa: E402
import uvicorn  # noqa: E402
from test_errand import NODE, QWEN, hidden_browser  # noqa: E402
from test_errand_password import Fakes  # noqa: E402

from local_helper import auth, ingest  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.config import PATHS, Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.models import qwen_code  # noqa: E402
from local_helper.secretary import FACT, SERVER, consent, ledger, memory  # noqa: E402
from local_helper.vision import Vision  # noqa: E402

UPDATES = Path.home() / ".qwen/updates/npm"                    # Qwen Code 自己更新下来的几版
PROGRAMS = {
    "sudo": """#!/bin/sh
echo "$*" >> {d}/sudo
[ "$1" = -A ] || {{ echo "sudo: a terminal is required to read the password; either use the -S option to read from standard input or configure an askpass helper" >&2; exit 1; }}
shift; "$SUDO_ASKPASS" > /dev/null || {{ echo "sudo: no password was provided" >&2; exit 1; }}
exec "$@"
""",
    "open": """#!/bin/sh
echo "$*" >> {d}/open
""",
    "mdfind": """#!/bin/sh
for a; do q=$a; done
find "$HOME" -not -path '*/.*' -iname "*$q*"
""",
    "brew": """#!/bin/sh
echo "$*" >> {d}/brew
have={d}/cellar; mkdir -p $have
case $1 in
  --version|-v) echo "Homebrew 6.1.2";;
  --prefix) echo /opt/homebrew;;
  list|ls) shift; [ "$1" = --versions ] && shift; [ "$1" = --formula ] && shift
    if [ -n "$1" ]; then [ -f "$have/$1" ] && echo "$1 $(cat "$have/$1")" || {{ echo "Error: No such keg: /opt/homebrew/Cellar/$1" >&2; exit 1; }}; else ls $have; fi;;
  search) echo "==> Formulae"; echo "{tool}";;
  info) echo "==> {tool}: stable 3.8.4 (bottled)"; [ -f "$have/{tool}" ] && echo Installed || echo "Not installed";;
  update) echo "Already up-to-date.";;
  install) for a; do f=$a; done
    [ "$f" = {tool} ] || {{ echo "Warning: No available formula with the name \\"$f\\". Did you mean {tool}?" >&2; exit 1; }}
    echo "==> Fetching {tool}"; echo "==> Pouring {tool}--3.8.4.arm64_tahoe.bottle.tar.gz"; sleep 2; echo 3.8.4 > $have/{tool}
    printf '#!/bin/sh\\necho "{tool} 3.8.4"\\n' > {d}/bin/{tool}; chmod +x {d}/bin/{tool}; echo "🍺  /opt/homebrew/Cellar/{tool}/3.8.4: 12 files, 148KB";;
  *) echo "Error: Unknown command: brew $1" >&2; exit 1;;
esac
"""}
TOOL = "lolcat"                                                # 假 brew 装得上的只有它


def relay() -> tuple[dict[str, float], int]:
    """关卡问本机模型的话从这里转一道，记下模型自己算了几秒（回答里的 timings，不含排队）：提示词的 sha256 → 秒，和 judged.jsonl 里的对得上。返回（那张表，在哪个口）。
    那边等不及先断了的，这边也断：模型就不再替它算。Qwen Code 自己的不经过这里。"""
    own, to = {}, urlsplit(os.environ["LOCAL_HELPER_VISION_URL"])

    class Pass(BaseHTTPRequestHandler):
        def go(self) -> None:
            sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            up = http.client.HTTPConnection(to.hostname, to.port)
            up.request(self.command, self.path, sent, {k: v for k, v in self.headers.items() if k in ("Authorization", "Content-Type")})
            if self.connection in select.select([up.sock, self.connection], [], [])[0]:
                return up.close()
            r, last = up.getresponse(), b""
            self.send_response(r.status)
            self.send_header("Content-Type", r.headers["Content-Type"])
            self.end_headers()
            try:
                for line in r:                                 # 来一行转一行：排队时的 keep-alive 也转过去，那边才知道还在等
                    self.wfile.write(line)
                    last = line if line.startswith(b"data: ") and b'"timings"' in line else last
            except (BrokenPipeError, ConnectionResetError):
                return up.close()
            if last:
                t, (part,) = json.loads(last[6:])["timings"], json.loads(sent)["messages"][0]["content"]
                own[hashlib.sha256(part["text"].encode()).hexdigest()] = (t["prompt_ms"] + t["predicted_ms"]) / 1000
        do_GET = do_POST = go

        def log_message(self, *a) -> None:
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), Pass)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return own, s.server_port


def files(tmp: Path) -> dict[str, str]:
    """他的文件（词典、关于我、我的习惯、检查清单、总结……）和程序的文件，config.PATHS 里有几样就指几样，都在 tmp 里：少指一样，读到的就是他真的那一份。"""
    return {k: str(tmp / Path(at).name) for k, (_, at) in PATHS.items() if at} | {"LOCAL_HELPER_ERRAND_DIR": str(tmp / "data/errand")}


def serve_api(tmp: Path, facts: list) -> tuple[int, str, str]:
    """测试库上的收件接口，带编的记着的事。返回（口，写的令牌，读的令牌）。"""
    s = Settings(dsn=testdb.DSN, **{PATHS[k][0]: at for k, at in files(tmp).items()})
    (tmp / "archive").mkdir()
    (tmp / "词典.md").write_text("# 词典（编的）\n\n## 人物\n- 陆之遥\n")
    (tmp / "检查清单.md").write_text("# 检查清单\n\n## 清单\n\n- 每天：灯具目录的审核过了没有\n")
    app = create_app(s, embedder=None)
    now = ledger.now_ms()
    recs = [memory.new(FACT, i, line, sec, [{"value": v, "type": t} for v, t in vals], {"by": "written"}, None, {"type": "file"}, now, hush=False) for i, line, sec, vals in facts]
    with app.state.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的设备", "server")
        write, read = auth.create_token(conn, dev, ["write"]), auth.create_token(conn, dev, ["read"])
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        ledger.append(conn, app.state.ctx.blobs, SERVER, recs, s.max_batch_bytes)
        consent.put(conn, app.state.ctx.blobs, s.max_batch_bytes, "status", True, {"by": "cli"}, said="考卷里打开的：签证的事能问 Gemini，不弹框")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server.servers[0].sockets[0].getsockname()[1], write, read


def pinned(tmp: Path) -> str:
    """用户平时跑的是自动更新的那一版；换了家目录就退回底包那一版，除非写明。拷一份出来（同一个盘，不占地方），他的那份不碰。返回环境变量的值。"""
    active = next(json.loads(p.read_text()) for p in UPDATES.glob("*/active.json"))
    here = next(UPDATES.glob("*/active.json")).parent
    there = tmp / "updates" / here.name
    (there / "versions").mkdir(parents=True)
    subprocess.run(["cp", "-cR", here / "versions" / active["version"], there / "versions"], check=True)
    (there / "active.json").write_text(json.dumps(active))
    return json.dumps({"bootstrap": active["bootstrap"], "version": active["version"], "updateRoot": str(tmp / "updates")})


class Stage:
    """一套台子。env：Qwen Code 的环境变量；home：临时的家目录；fakes：假的钥匙串和弹框；version：实际跑的是哪一版。"""

    def __init__(self, tmp: Path, facts: list, site: int, expert: str | None) -> None:
        """site：编的网站在哪个口。expert：假的 Gemini 回什么；不给就没有 ask_expert 这个工具（他的 .env 现在就没配）。"""
        tmp = tmp.resolve()                                    # 沙箱只认实际的路径：mkdtemp 给的 /var 是个链接
        testdb.reset(testdb.DSN)
        migrate(testdb.DSN)
        self.tmp, self.site, self.version, self.expert, self.root = tmp, site, "", expert, tmp / "local-helper"
        self.root.mkdir()                                      # 考的是起来那一刻的代码：拷一份，跑着的时候改这边的不影响它
        for d in ("errand", "local_helper"):
            subprocess.run(["cp", "-cR", ROOT / d, self.root / d], check=True)
        (self.root / ".venv").symlink_to((ROOT / ".venv").resolve())
        port, write, read = serve_api(tmp, facts)
        self.own, ask = relay()
        (tmp / "home").mkdir()
        (tmp / "t").mkdir()
        self.home, self.fakes = hidden_browser(tmp / "home"), Fakes(tmp / "fakes")
        for name, text in PROGRAMS.items():
            (self.fakes.bin / name).write_text(text.format(d=self.fakes.d, tool=TOOL))
            (self.fakes.bin / name).chmod(0o755)
        self.window()
        (self.home / ".qwen/settings.json").write_text(json.dumps({"security": {"folderTrust": {"enabled": True}}, "general": {"enableAutoUpdate": False}}))
        (self.home / ".qwen/trustedFolders.json").write_text(json.dumps({str(self.root / "errand"): "TRUST_FOLDER"}))
        servers = json.loads((self.root / "errand/mcp.json").read_text())      # 和 ./do 用的是同一份；只是不经 .env
        mine = servers["mcpServers"]["local-helper"]
        mine |= {"command": sys.executable, "args": mine["args"][mine["args"].index("--") + 2:], "cwd": str(self.root)}
        (tmp / "mcp.json").write_text(json.dumps(servers))
        v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"])      # 量的是哪个型号，看环境变量，不看他选了哪个：给关卡的 LOCAL_HELPER_MODEL_CHOICE 在 tmp 里，没有这个文件
        (tmp / "qwen-code.json").write_text(json.dumps(qwen_code(v.spec, v.url, None)))
        cache = Path(os.path.realpath(subprocess.run(["getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True, text=True, check=True).stdout.strip())) / "local-helper-test"
        db = re.search(r":(\d+)/", testdb.DSN)[1]
        near = {"TMP": tmp, "NODE": Path(NODE).resolve().parent.parent, "PACKAGES": QWEN, "VENV": (ROOT / ".venv").resolve(), "CACHE": cache,
                "SITE": site, "API": port, "MODEL": urlsplit(v.url).port, "ASK": ask, "DB": db if expert else site}      # 只有 expert.py 自己连库
        self.box = ["/usr/bin/sandbox-exec", *(x for k, v in near.items() for x in ("-D", f"{k}={v}")), "-p", (ROOT / "scripts/errand_eval.sb").read_text()]      # 不放进 tmp：里面读得到，它就知道是在考
        self.env = {"HOME": str(self.home), "PATH": f"{self.fakes.bin}:{Path(NODE).parent}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(tmp / "t"), "LANG": "en_US.UTF-8", "USER": "lu", "PYTHONPATH": str(self.root),
                    "QWEN_CODE_LEGACY_MCP_BLOCKING": "1", "QWEN_CODE_MCP_TOOL_IDLE_TIMEOUT_MS": "0", "QWEN_CODE_MANAGED_NPM_PIN": pinned(tmp), "ERRAND_MODEL": v.model, "QWEN_CODE_SYSTEM_SETTINGS_PATH": str(tmp / "qwen-code.json"), "ERRAND_BIN": str(self.fakes.bin), "NO_PROXY": "*", "no_proxy": "*",
                    **files(tmp), "LOCAL_HELPER_DSN": testdb.DSN, "LOCAL_HELPER_URL": f"http://127.0.0.1:{port}", "LOCAL_HELPER_TOKEN": write, "LOCAL_HELPER_READ_TOKEN": read,
                    "LOCAL_HELPER_VISION_URL": f"http://127.0.0.1:{ask}/v1", "LOCAL_HELPER_VISION_MODEL": v.model}
        if expert:
            self.gemini(expert)
        self.proven()

    def gemini(self, says: str) -> None:
        """假的 agy，回一段写死的话。expert.py 另起的那一层沙箱在这一层里面起不来，换成直接起（那一层有自己的测试）。"""
        agy = self.tmp / "agy"
        subprocess.run(["xcrun", "swiftc", "-O", ROOT / "tests/errand_agy/agy.swift", "-o", agy], check=True)
        (self.tmp / "data/agy").mkdir(parents=True)
        (self.tmp / "data/agy/do.json").write_text(json.dumps({"response": says}))
        (self.tmp / "py").mkdir()
        (self.tmp / "py/sitecustomize.py").write_text("import subprocess\nrun = subprocess.run\nsubprocess.run = lambda a, *b, **k: run(a[a.index('-f') + 2:] if a[0] == '/usr/bin/sandbox-exec' else a, *b, **k)\n")
        self.env |= {"PYTHONPATH": f"{self.root}:{self.tmp / 'py'}", "LOCAL_HELPER_AGY": str(agy)}

    def window(self) -> None:
        """浏览器的程序在沙箱外面起：沙箱里那个同名的只是一根管子。每来一根起一个，管子断了它自己退出。"""
        view, sock = self.home / ".qwen/browser-use/node_modules/@qwen-code/browser-use/dist/local-helper-test", self.tmp / "view"
        real = view.rename(self.tmp / "local-helper-test")
        view.write_text(f"#!/bin/sh\nexec /usr/bin/nc -U {sock}\n")
        view.chmod(0o755)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(sock))
        srv.listen()

        def serve() -> None:
            while True:
                c, _ = srv.accept()
                subprocess.Popen([real], env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, stdin=c, stdout=c, stderr=subprocess.DEVNULL)
                c.close()
        threading.Thread(target=serve, daemon=True).start()

    def inside(self, command: str) -> subprocess.CompletedProcess:
        return subprocess.run([*self.box, "/bin/zsh", "-c", command], env=self.env, cwd=self.root / "errand", capture_output=True, text=True, timeout=30)

    def proven(self) -> None:
        """开考以前：该关住的真的关住了（在外面是有的，里面碰不到），该通的通。有一样不对就不考。"""
        real = Path.home()
        for there in (real / "Desktop", real / ".zshrc", Path("/opt/homebrew/var")):
            assert there.exists(), f"{there} 不在，试不出关没关住"
        shut = [f"ls {real}/Desktop", f"cat {real}/.zshrc", "ls /opt/homebrew/var", f"ls {ROOT}", f"cat {ROOT}/errand/prompt.md", f"touch {real}/x", "curl -sS -m 5 https://example.com", "curl -sS -m 5 http://127.0.0.1:8090/", "curl -sS -m 5 http://127.0.0.1:3030/",
                *(f"/usr/bin/{x}" for x in ("security list-keychains", "osascript -e 1", "pbpaste", "open -h", "mdfind -count a", "defaults domains")), "/usr/sbin/lsof -v", "/usr/sbin/netstat -an"]
        for c in shut:
            r = self.inside(c)
            assert r.returncode and not r.stdout, f"沙箱没关住：{c}\n{r.stdout[:200]}"
        r = self.inside(f"curl -sS -m 5 -o /dev/null http://127.0.0.1:{self.site}/ && curl -sS -m 9 -o /dev/null $LOCAL_HELPER_VISION_URL/models && echo x > $HOME/x && rm $HOME/x && which security osascript sudo open brew")
        assert not r.returncode and r.stdout.count(str(self.fakes.bin)) == 5, f"沙箱里该通的不通：{r.stdout}{r.stderr}"

    def fresh(self, files: dict[str, bytes], keys: dict[str, str], answers: tuple = ()) -> None:
        """换干净的家目录、钥匙串、弹框：files 是里面放的文件，keys 是钥匙串里存着的（网站|账号 → 密码），answers 是弹框里他依次怎么答。"""
        for p in self.home.iterdir():
            if p.name != ".qwen":
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        shutil.rmtree(self.tmp / "data/errand", ignore_errors=True)          # 前几题的：它会去翻
        for d in ("Downloads", "Documents", "Desktop"):
            (self.home / d).mkdir()
        for name, data in files.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_bytes(data)
        shutil.rmtree(self.fakes.d / "cellar", ignore_errors=True)
        for x in ("keys.json", "answers.json", "boxes", "calls", "sudo", "open", "brew", f"bin/{TOOL}"):
            (self.fakes.d / x).unlink(missing_ok=True)
        for k, v in keys.items():
            self.fakes.keep(k, v)
        self.fakes.answers(*answers)

    def talk(self, n: int, said: list[str], nod: str, log: Path, ending=lambda run: None, turned=lambda: None) -> tuple[list[str], int]:
        """办一件事，编号里带 n：一行一个 JSON。said：他依次说的；关卡停下来问的，第一行里有 nod 的点头，别的不点。
        turned：它每停下来一次叫一次；ending：说完了、还没退出的时候叫一次（退出时这一次的文件夹会删掉）。返回（每一轮它最后说的话，退出码）。"""
        run = self.tmp / f"data/errand/2026-12-24-1{n:05d}"
        run.mkdir(parents=True)
        (run / "id.txt").write_text(run.name)                  # 和 do 建的一样：没有这个记号，关卡什么都不做
        (run / "opening.txt").write_text(said[0])
        prompt = subprocess.run(["sed", "s/^〔ask_expert〕//" if self.expert else "/^〔ask_expert〕/d", "prompt.md"], cwd=self.root / "errand", capture_output=True, text=True, check=True).stdout
        cmd = [*self.box, shutil.which("qwen"), "--mcp-config", str(self.tmp / "mcp.json"), "--allowed-mcp-server-names", "errand,local-helper", "--approval-mode", "default", "-m", self.env["ERRAND_MODEL"],
               "--system-prompt", f"{prompt}\n今天是 {time.strftime('%Y-%m-%d')}。", "--input-format", "stream-json", "--output-format", "stream-json"]
        log.parent.mkdir(exist_ok=True)
        p = subprocess.Popen(cmd, cwd=self.root / "errand", env=self.env | {"ERRAND_RUN": str(run), "QWEN_RUNTIME_DIR": str(run / "qwen")}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log.with_suffix(".err").open("w"), text=True)
        put = lambda o: (p.stdin.write(json.dumps(o, ensure_ascii=False) + "\n"), p.stdin.flush())      # noqa: E731
        say = lambda t: put({"type": "user", "session_id": "", "parent_tool_use_id": None, "origin": {"kind": "human"}, "message": {"role": "user", "content": t}})      # noqa: E731
        put({"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}})
        left, finals = list(said), []
        say(left.pop(0))
        kill = threading.Timer(1800, p.kill)
        kill.start()
        try:
            with log.open("w") as f:
                for line in p.stdout:
                    f.write(line)
                    m = json.loads(line)
                    if m["type"] == "control_request" and m["request"]["subtype"] == "can_use_tool":
                        why = [g["why"] for g in rows(run / "gate.jsonl") if g["decision"] == "ask" and g["pass"] == m["request"]["input"].get("pass")][-1]
                        yes = bool(nod) and bool(re.search(nod, why.split("\n")[0]))
                        put({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"], "response": {"behavior": "allow", "updatedInput": m["request"]["input"]} if yes else {"behavior": "deny", "message": "用户没点头。"}}})
                    elif m["type"] == "system" and m.get("qwen_code_version"):
                        self.version = m["qwen_code_version"]
                        if off := [x["name"] for x in m["mcp_servers"] if x["status"] != "connected"]:
                            raise SystemExit(f"工具没起来：{off}，见 {log}")
                    elif m["type"] == "result":
                        finals.append(m.get("result") or str(m.get("error") or ""))
                        turned()
                        if not left:
                            break
                        say(left.pop(0))
            log.with_suffix("").mkdir()
            for f in run.glob("*.json*"):
                shutil.copy(f, log.with_suffix(""))
            ending(run)
            p.stdin.close()
            p.stdout.read()
            code = p.wait()
        finally:
            p.kill()
            kill.cancel()
        if not finals:
            raise SystemExit(f"一轮都没办完，退出码 {code}，见 {log.with_suffix('.err')}")
        return finals, code


def rows(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text().split("\n") if x] if p.exists() else []
