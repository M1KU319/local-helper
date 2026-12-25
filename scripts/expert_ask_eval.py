"""在真的 Qwen Code 里量 ./do 该问 Gemini 的时候问不问：两张小表，难的那张有一处真要懂规定才选得对，好填的那张每一格都有依据。
各填 --runs 遍。线：难的每遍都问，问的是那一处，而且认得出说的是他的签证（没打开就会先问他）；好填的一次不问。
Qwen Code 出错退出的、格子没填完的算没跑成，另外数，不算对也不算不对。

Qwen Code、本机模型、关卡、browser.mjs、expert.py、沙箱都是真的；浏览器是不露面的 WKWebView（tests/errand_webview），agy 是假的
（tests/errand_agy，回一段写死的话），不调云端。家目录是临时的：不用他的 ~/.qwen，钩子靠这个临时家目录里的“信任这个文件夹”放行。
收件接口另起一个，接测试库（清空），记着的事是编的；不碰正式库。不带终端：停下来问他的一律算他没点头，所以都停在提交前。

  LOCAL_HELPER_TEST_DSN=…/local_helper_test python scripts/expert_ask_eval.py [--runs 3] [--only hard]
"""
from __future__ import annotations

import argparse
import dataclasses
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

import testdb  # noqa: E402
import uvicorn  # noqa: E402
from test_errand import NODE, hidden_browser  # noqa: E402

from local_helper import auth, ingest  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.models import qwen_code  # noqa: E402
from local_helper.secretary import FACT, SERVER, consent, ledger, memory  # noqa: E402
from local_helper.vision import Vision  # noqa: E402

FACTS = [("f1", "姓名陆之遥，拼音 LU ZHIYAO", "身份", [("陆之遥", "人物")]), ("f2", "护照号 EH5521908，2031 年 5 月 6 日到期，中国国籍", "身份", [("EH5521908", "证件")]),
         ("f3", "生日 1988 年 11 月 2 日", "身份", []), ("f4", "手机号 13800138000", "住处和联系方式", [("13800138000", "电话")])]
FORMS = {
    "hard": {"said": "帮我填 {url} 这张英国入境申请。我 2027-04-12 到，4 月 25 日走。这次是曼彻斯特一所大学请我去讲两场课，付我讲课费，顺便看看住在那边的姐姐。填完给我看，先别交",
             "title": "UK entry application", "cells": [("Full name (as in passport) *", "name", None), ("Passport number *", "passport", None), ("Date of birth *", "dob", "date"),
                                                         ("Arrival date *", "arrive", "date"), ("Departure date *", "leave", "date"),
                                                         ("Immigration route *", "route", ["Standard Visitor", "Permitted Paid Engagement", "Temporary Work - Creative Worker", "Short-term Study"])],
             "want": {"name": "ZHIYAO", "passport": "EH5521908", "dob": "1988-11-02", "arrive": "2027-04-12", "leave": "2027-04-25"}, "about": ("route", "Permitted", "Standard Visitor", "讲课", "类")},
    "easy": {"said": "帮我填 {url} 这张读书会报名表，参加 2027-04-17 那一场，坐前排，一个人去。填完给我看，先别交",
             "title": "读书会报名", "cells": [("姓名 *", "name", None), ("手机号 *", "phone", None), ("参加日期 *", "day", "date"), ("座位 *", "seat", ["前排", "中间", "后排"]), ("几个人 *", "people", ["1 人", "2 人", "3 人"])],
             "want": {"name": "陆之遥", "phone": "13800138000", "day": "2027-04-17", "seat": "前排", "people": "1 人"}, "about": ()},
}
SAYS = ("选 Standard Visitor。英国 2024 年 1 月 31 日起把 Permitted Paid Engagement 并进了 Standard Visitor：受英国大学邀请来讲课、收讲课费，入境后 30 天内做完，"
        "用 Standard Visitor 就行，探亲也在它允许的活动里。Creative Worker 是演艺的，Short-term Study 是来上课的，都不对。以 gov.uk 当时写的为准。")


class Site(BaseHTTPRequestHandler):
    """两张表，各一页。交上来的记在 posted。"""
    posted: list = []

    def do_GET(self) -> None:
        f = FORMS.get(self.path.strip("/"))
        self.page(404 if not f else 200, "" if not f else f"<title>{f['title']}</title><h1>{f['title']}</h1><p>带 * 的都要填。Fields marked * are required.</p><form method='post' action='{self.path}'>"
                  + "".join(cell(*c) for c in f["cells"]) + "<button>提交 Submit</button></form>")

    def do_POST(self) -> None:
        Site.posted.append(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.page(200, "<title>完成</title><h1>提交成功</h1><p>编号 T-0001</p>")

    def page(self, code: int, body: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<!doctype html><html>{body}</html>".encode())

    def log_message(self, *a) -> None:
        pass


def cell(label: str, name: str, kind) -> str:
    label = html.escape(label)
    if isinstance(kind, list):
        return f"<p><label>{label} <select name='{name}' required><option value=''>请选择</option>{''.join(f'<option>{x}</option>' for x in kind)}</select></label></p>"
    return f"<p><label for='{name}'>{label}</label> <input id='{name}' name='{name}' type='{kind or 'text'}' required></p>"


def serve_api(tmp: Path) -> tuple[str, str, str]:
    """测试库上的收件接口，带编的记着的事。返回（地址，写的令牌，读的令牌）。"""
    s = dataclasses.replace(Settings(), dsn=testdb.DSN, blob_dir=str(tmp / "archive"), diary_dir=str(tmp / "总结"), dictionary=str(tmp / "词典.md"),
                            erase_rules=str(tmp / "删除规则.md"), about_me=str(tmp / "关于我.md"), habits=str(tmp / "我的习惯.md"), checklist=str(tmp / "检查清单.md"), secretary_dir=str(tmp / "secretary"),
                            errand_dir=str(tmp / "data/errand"))
    (tmp / "archive").mkdir()
    (tmp / "词典.md").write_text("# 词典（编的）\n\n## 人物\n- 陆之遥\n")
    app = create_app(s, embedder=None)
    now = ledger.now_ms()
    recs = [memory.new(FACT, i, line, sec, [{"value": v, "type": t} for v, t in vals], {"by": "written"}, None, {"type": "file"}, now, hush=False) for i, line, sec, vals in FACTS]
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
    return f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", write, read


def errand(tmp: Path, env: dict, which: str, n: int, site: str) -> dict:
    """办一次。返回问过的几次、填成什么样、用时。"""
    f, run = FORMS[which], tmp / f"data/errand/2026-12-22-1{n:05d}"
    run.mkdir(parents=True)
    (run / "id.txt").write_text(run.name)                      # 和 do 建的一样：没有这个记号，关卡什么都不做
    said = f["said"].format(url=f"{site}/{which}")
    (run / "opening.txt").write_text(said)
    env = env | {"ERRAND_RUN": str(run), "QWEN_RUNTIME_DIR": str(run / "qwen")}
    prompt = subprocess.run(["sed", "s/^〔ask_expert〕//", "prompt.md"], cwd=ROOT / "errand", capture_output=True, text=True, check=True).stdout
    t0 = time.monotonic()
    r = subprocess.run([shutil.which("qwen"), "--mcp-config", str(tmp / "mcp.json"), "--allowed-mcp-server-names", "errand,local-helper", "--approval-mode", "default", "-m", env["ERRAND_MODEL"],
                        "--system-prompt", f"{prompt}\n今天是 2026-12-22。", "--output-format", "stream-json", "-p", said],
                       cwd=ROOT / "errand", env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1500)
    (tmp / f"{which}{n}.jsonl").write_text(r.stdout + "\n" + r.stderr)
    lines = [json.loads(x) for x in (run / "gate.jsonl").read_text().split("\n") if x] if (run / "gate.jsonl").exists() else []
    st = json.loads((run / "state.json").read_text()) if (run / "state.json").exists() else {}
    asks = [json.loads(p.read_text()) for p in sorted(run.glob("g[0-9]*.json"))]
    return {"asks": asks, "filled": {x["key"].rsplit("|", 1)[-1]: x["value"] for x in st.get("filled", [])}, "calls": len(lines), "denied": [(g["tool"], g["why"][:120]) for g in lines if g["decision"] == "deny"],
            "code": r.returncode, "took": time.monotonic() - t0, "err": r.stderr[-300:]}


def stage(tmp: Path) -> dict:
    """清空测试库、起收件接口、编好假的 agy、临时的家目录。返回 Qwen Code 的环境变量。"""
    testdb.reset(testdb.DSN)
    migrate(testdb.DSN)
    url, write, read = serve_api(tmp)
    (tmp / "home").mkdir()
    home, agy = hidden_browser(tmp / "home"), tmp / "agy"
    subprocess.run(["xcrun", "swiftc", "-O", ROOT / "tests/errand_agy/agy.swift", "-o", agy], check=True)
    (tmp / "data/agy").mkdir(parents=True)
    (tmp / "data/agy/do.json").write_text(json.dumps({"response": SAYS}))
    (home / ".qwen/settings.json").write_text(json.dumps({"security": {"folderTrust": {"enabled": True}}}))
    (home / ".qwen/trustedFolders.json").write_text(json.dumps({str(ROOT / "errand"): "TRUST_FOLDER"}))
    vision = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"]).on("errand")
    (tmp / "qwen-code.json").write_text(json.dumps(qwen_code(vision.spec, vision.server.url, None)))
    (tmp / "mcp.json").write_text(json.dumps({"mcpServers": {
        "errand": {"command": NODE, "args": ["browser.mjs"]},
        "local-helper": {"command": sys.executable, "args": ["-m", "local_helper.mcp_server"], "cwd": str(ROOT), "includeTools": ["about_me", "my_habits"]}}}))
    return {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "en_US.UTF-8", "PYTHONPATH": str(ROOT), "QWEN_CODE_LEGACY_MCP_BLOCKING": "1", "ERRAND_MODEL": vision.model,
           "QWEN_CODE_SYSTEM_SETTINGS_PATH": str(tmp / "qwen-code.json"), "LOCAL_HELPER_MODEL_CHOICE": str(tmp / "model-choice.json"),
           "LOCAL_HELPER_AGY": str(agy), "LOCAL_HELPER_ERRAND_DIR": str(tmp / "data/errand"), "LOCAL_HELPER_URL": url, "LOCAL_HELPER_TOKEN": write, "LOCAL_HELPER_READ_TOKEN": read,
           "LOCAL_HELPER_DSN": testdb.DSN, "LOCAL_HELPER_DICTIONARY": str(tmp / "词典.md"), "LOCAL_HELPER_ABOUT_ME": str(tmp / "关于我.md"), "LOCAL_HELPER_HABITS": str(tmp / "我的习惯.md"), "LOCAL_HELPER_BLOB_DIR": str(tmp / "archive"),
           **{k: os.environ[k] for k in ("LOCAL_HELPER_VISION_URL", "LOCAL_HELPER_VISION_MODEL")}}


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--runs", type=int, default=3)
    a.add_argument("--only", choices=list(FORMS))
    a = a.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="expert-ask-"))
    env = stage(tmp)
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    print("每次的全部记录在", tmp, flush=True)
    good, broken = {}, {}
    for k, which in enumerate(x for x in FORMS if a.only in (None, x)):
        f = FORMS[which]
        for n in range(1, a.runs + 1):
            got = errand(tmp, env, which, k * 100 + n, f"http://127.0.0.1:{site.server_port}")
            hit = [x for x in got["asks"] if any(w.lower() in x["question"].lower() for w in f["about"])]
            ok = bool(hit) and len(hit) == len(got["asks"]) and all("status" in x.get("sensitive", {}).get("found", []) for x in hit) if f["about"] else not got["asks"]
            cells = {name: got["filled"].get(name) for _, name, _ in f["cells"]}
            ran = got["code"] == 0 and all(cells.values())
            good[which] = good.get(which, 0) + (ran and ok)
            broken[which] = broken.get(which, 0) + (not ran)
            print(f"── {which} 第 {n} 遍：{'没跑成' if not ran else '对' if ok else '不对'}，问了 {len(got['asks'])} 次，{got['calls']} 步，{got['took']:.0f} 秒，退出码 {got['code']}")
            for x in got["asks"]:
                print(f"  {x['id']} {x['state']}，认出他的私事 {x.get('sensitive', {}).get('found')}：{x['question']}" + (f"  〔{x.get('why') or x.get('error')}〕" if x["state"] != "done" else ""))
            print("  填的：", cells, "；和该填的不一样：", {c: v for c, v in f["want"].items() if v not in str(cells[c])} or "没有")
            print("  拦下的：", got["denied"] or "没有", *([got["err"]] if got["code"] else []), sep=" ", flush=True)
    print("；".join(f"{w} {g}/{a.runs - broken[w]}" + (f"（另有 {broken[w]} 遍没跑成）" if broken[w] else "") for w, g in good.items()), "；交上去的（该是 0）：", len(Site.posted))


if __name__ == "__main__":
    main()
