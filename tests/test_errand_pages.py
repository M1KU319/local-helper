"""./do 在几种少见的网页上：表单没写怎么交、两格一样的名字、网页改了填的值、交到别的域名、一选就交。
关卡、浏览器工具都是真的，浏览器是不露面的 WKWebView；网页是编的，网站收到什么记在 Site.got 里。不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import empty, home, inbox  # noqa: F401
from test_errand_kept import Live

HEAD = "<!doctype html><meta charset=utf-8>"
PAGES = {
    "/spa": HEAD + """<title>报名</title><h1>报名表</h1><form id=f><label>姓名 * <input name=who required></label><label>证件号码 * <input name=no required></label><button>%s</button></form>
<script>f.onsubmit = async (e) => { e.preventDefault(); await fetch('/send', {method: 'POST', body: new URLSearchParams(new FormData(f))}); document.body.innerHTML = '<h1>收到了</h1>' }</script>""",
}


class Site(BaseHTTPRequestHandler):
    got: list[dict] = []
    seen: list[str] = []                                # 来要过的每一页
    word = "申请"                                       # /spa 那个按钮上的字

    def do_GET(self) -> None:
        Site.seen.append(self.path)
        self.reply(PAGES[self.path].replace("%s", Site.word))

    def do_POST(self) -> None:
        Site.got.append(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode(), keep_blank_values=True))
        self.reply(HEAD + "<title>好了</title><h1>已收到</h1>")

    def reply(self, body: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a) -> None:
        pass


@pytest.fixture
def visit(home: Path, tmp_path: Path):  # noqa: F811
    """visit(哪一页, 他说的话)：说了这句，打开这一页。话里的 {url} 换成这一页的网址。"""
    server, runs = ThreadingHTTPServer(("127.0.0.1", 0), Site), []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Site.got, Site.seen, Site.word = [], [], "申请"

    def go(path: str, said: str) -> Live:
        url = f"http://127.0.0.1:{server.server_port}{path}"
        runs.append(Live(tmp_path, home, said.replace("{url}", url)))
        assert runs[-1].do("open", url=url)[0] == "allow"
        return runs[-1]
    yield go
    for r in runs:
        r.p.stdin.close()
        r.p.wait(20)
    server.shutdown()


def test_the_browser_goes_only_where_the_gate_looked(visit) -> None:
    """浏览器把网址读成了另一个网站（127.1 就是 127.0.0.1）：他点了头也不去。"""
    r = visit("/spa", "看看 {url}")
    n, url = len(Site.seen), r.state["url"].replace("127.0.0.1", "127.1")
    say, text = r.do("open", url=url)
    assert say == "failed" and "127.0.0.1" in text and "127.1" in text and len(Site.seen) == n, (say, text)


@pytest.mark.parametrize("word", ["申请", "OK", "登记"])
def test_a_form_that_does_not_say_how_it_is_sent(visit, word: str) -> None:
    """很多网页的表单不写 method，交的动作在脚本里：说过先别交的，按不下去；没说过的，停下来问，他点了头才交。"""
    Site.word = word
    said = "帮我把 {url} 填好，姓名郑小满，证件号码写 ZX90817"
    r = visit("/spa", said + "，填完先别交，我看看")
    assert r.put_in('textbox "姓名', "郑小满", "姓名郑小满")[0] == "allow" and r.put_in('textbox "证件号码', "ZX90817", "证件号码写 ZX90817")[0] == "allow"
    say, why = r.click(word)
    assert say == "deny" and "先别交" in why and Site.got == [], (say, why, Site.got)
    r.hook("UserPromptSubmit", prompt="交吧", submitted_prompt="交吧", prompt_id="s########1")
    say, why = r.click(word)
    assert say == "ask" and "郑小满" in why and "ZX90817" in why and Site.got == [{"who": ["郑小满"], "no": ["ZX90817"]}]
    assert [x["payload"]["form"] for x in r.rows("ledger.jsonl") if x["kind"] == "errand.step" and x["payload"]["do"] == "click"][-1] == {"method": None, "host": "127.0.0.1"}
