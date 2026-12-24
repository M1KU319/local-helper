"""./do 在几种少见的网页上：表单没写怎么交、两格一样的名字、网页改了填的值、交到别的域名、一选就交。
关卡、浏览器工具都是真的，浏览器是不露面的 WKWebView；网页是编的，网站收到什么记在 Site.got 里。不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import Inbox, empty, home, inbox  # noqa: F401
from test_errand_kept import Live

HEAD = "<!doctype html><meta charset=utf-8>"
PAGES = {
    "/spa": HEAD + """<title>报名</title><h1>报名表</h1><form id=f><label>姓名 * <input name=who required></label><label>证件号码 * <input name=no required></label><button>%s</button></form>
<script>f.onsubmit = async (e) => { e.preventDefault(); await fetch('/send', {method: 'POST', body: new URLSearchParams(new FormData(f))}); document.body.innerHTML = '<h1>收到了</h1>' }</script>""",
    "/cut": HEAD + """<title>报名</title><h1>报名表</h1><form method=post action=/send><label>护照号码 * <input name=no required oninput="value = value.slice(0, 8)"></label><label>手机号码 <input name=tel oninput="value = value.replace(/(...)(....)(....)/, '$1 $2 $3')"></label>
<label>姓名 <input name=who></label><button>提交</button></form>""",
    "/two": HEAD + """<title>订票</title><h1>两位旅客</h1><form method=post action=/send><div id=rows><p><label>姓名 * <input name="name[]" required></label></p><p><label>姓名 * <input name="name[]" required></label></p></div>
<button type=button onclick="rows.append(rows.lastElementChild.cloneNode(true)); rows.lastElementChild.querySelector('input').value = ''">加一位</button><button type=button onclick="rows.firstElementChild.remove()">删第一位</button><button>提交订单</button></form>""",
    "/sexes": HEAD + "<title>两位旅客</title><h1>两位旅客</h1><form method=post action=/send>" + "".join(
        f"<fieldset><legend>性别 *</legend><label><input type=radio name=sex{n} value=m required>男</label><label><input type=radio name=sex{n} value=f>女</label></fieldset>" for n in (1, 2)) + "<button>提交订单</button></form>",
    "/drawn": HEAD + "<title>两位旅客</title><h1>两位旅客</h1>" + '<div role=radiogroup aria-label=性别><span role=radio aria-label=男 aria-checked=false tabindex=0>男</span><span role=radio aria-label=女 aria-checked=false tabindex=0>女</span></div>' * 2
        + "<script>document.querySelectorAll('[role=radio]').forEach((r) => { r.onclick = () => { for (const o of r.parentElement.children) o.setAttribute('aria-checked', o === r) } })</script>",
    "/jump": HEAD + """<title>预约</title><h1>选时间</h1><form method=post action=/send><label>姓名 <input name=who></label><label>时间 <select name=at onchange="this.form.submit()"><option value="">请选择</option><option>上午</option><option>下午</option></select></label></form>""",
    "/tap": HEAD + """<title>预约</title><h1>选时间</h1><form method=post action=/send><fieldset><legend>时间</legend><label><input type=radio name=at value=am onchange="this.form.submit()">上午</label><label><input type=radio name=at value=pm>下午</label></fieldset></form>""",
    "/quiet": HEAD + """<title>预约</title><h1>选时间</h1><label>时间 <select id=at onchange="fetch('/send', {method: 'POST', body: 'at=1'}).then(() => { document.body.innerHTML = '<h1>已收到</h1>' })"><option value="">请选择</option><option>上午</option></select></label>""",
    "/blank": HEAD + """<title>预约</title><h1>选时间</h1><form action=/blank><label>时间 <select name=at onchange="this.form.submit()"><option value="">请选择</option><option>上午</option></select></label></form>""",
    "/again": HEAD + """<title>预约</title><h1>选时间</h1><form action=/again><label>国家 <select name=c onchange="this.form.submit()"><option value="">请选择</option><option>法国</option></select></label><label>城市 <input name=city></label></form>
<script>document.querySelector('select').value = new URLSearchParams(location.search).get('c') ?? ''</script>""",
}


class Site(BaseHTTPRequestHandler):
    got: list[dict] = []
    seen: list[str] = []                                # 来要过的每一页
    word = "申请"                                       # /spa 那个按钮上的字

    def do_GET(self) -> None:
        Site.seen.append(self.path)
        self.reply(PAGES[self.path.split("?")[0]].replace("%s", Site.word))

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


def test_two_cells_with_one_name(visit) -> None:
    """两位旅客两个「姓名」，网页上的名字、标签都一样：各是各的一格，空着一格说得出是第几个，两格都在清单里；加一行、删一行以后也不串。"""
    r = visit("/two", "帮我把 {url} 填好交了，两个人：郑小满和何大川，再加上江一帆")
    cells = lambda: re.findall(r'textbox "姓名[^\n]*?\[ref=(\w+)\]', r.shown)          # noqa: E731
    put = lambda n, name: r.do("fill", ref=cells()[n], value=name, basis="said", source=name)          # noqa: E731
    assert "同名的第 2 个" in r.shown and "姓名（第 2 个）" in put(1, "何大川")[1]
    say, why = r.click("提交订单")
    assert say == "deny" and "「姓名（第 1 个）」必填，还空着" in why and "第 2 个" not in why, why
    assert put(0, "郑小满")[0] == "allow"
    assert [x["value"] for x in r.state["seen"].values()] == ["郑小满", "何大川"]
    r.click("加一位")
    say, why = r.click("提交订单")
    assert say == "deny" and "「姓名（第 3 个）」必填，还空着" in why, why
    assert put(2, "江一帆")[0] == "allow"
    r.click("删第一位")
    assert [x["value"] for x in r.state["seen"].values()] == ["何大川", "江一帆"]
    say, why = r.click("提交订单")
    assert say == "ask" and "姓名（第 1 个）：现在是「何大川」，填的是「郑小满」" in why and "姓名（第 2 个）：现在是「江一帆」，填的是「何大川」" in why and "第 3 个" not in why, why
    assert Site.got == [{"name[]": ["何大川", "江一帆"]}]


@pytest.mark.parametrize("path", ["/sexes", "/drawn"])
def test_two_groups_of_choices_with_one_name(visit, path: str) -> None:
    """两组单选都叫「性别」：网页给了 name 的照它分开，没给的照第几组分开。"""
    r = visit(path, "帮我填 {url}，第一位是男，第二位是女")
    a, _, _, b = re.findall(r'radio "(?:男|女)[^\n]*?\[ref=(\w+)\]', r.shown)
    first, second = r.do("fill", ref=a, value="男", basis="said", source="第一位是男"), r.do("fill", ref=b, value="女", basis="said", source="第二位是女")
    assert first[0] == second[0] == "allow" and "性别（第 2 个）" in second[1], (first, second)
    r.do("look")
    assert [(x["label"], x["value"]) for x in r.state["seen"].values()] == [("性别", "男"), ("性别", "女")]


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("path,cell", [("/jump", 'combobox "时间'), ("/tap", 'radio "上午'), ("/quiet", 'combobox "时间')])
def test_a_choice_that_submits_by_itself(visit, path: str, cell: str, held: bool) -> None:
    """一选就自己交的下拉、单选：填完说得出网页自己走了，总账里记着，结论不是“还没交”；他说过先别交的，什么都不再做，先停下来告诉他。"""
    r = visit(path, "帮我把 {url} 填好，时间选上午" + "，填完先别交" * held)
    say, text = r.put_in(cell, "上午", "时间选上午")
    assert say == "allow" and "网页自己走了" in text and "已收到" in text and len(Site.got) == 1, (say, text)
    step = [x["payload"] for x in Inbox.got if x["kind"] == "errand.step" and x["payload"]["do"] == "fill"][-1]
    assert (step["state"], step["left"], step["value"]) == ("done", True, "上午")
    say, why = r.pre("open", {"url": r.state["url"]})
    assert (say, "告诉他" in why) == (("deny", True) if held else ("allow", False)), why
    told = r.hook("Stop")["systemMessage"]
    assert told.startswith("要你看") and "网页自己走了" in told and "还没交" not in told, told
    r.hook("UserPromptSubmit", prompt="好，知道了", submitted_prompt="好，知道了", prompt_id="s########1")
    again = r.hook("PreToolUse", tool_name="mcp__errand__open", tool_input={"url": r.state["url"]}, tool_use_id="t9", prompt_id="s########1")
    assert "permissionDecision" not in again["hookSpecificOutput"] and "pass" in again["hookSpecificOutput"]["updatedInput"], again


def test_a_choice_that_comes_back_empty(visit) -> None:
    """一选网页就重新装了一遍，这一格又空了：没填进去，还是交上去以后换了张新的，看不出，不说没填上，也不说还没交。"""
    r = visit("/blank", "帮我把 {url} 填好，时间选上午，填好就交")
    say, text = r.put_in('combobox "时间', "上午", "时间选上午")
    assert say == "allow" and "网页自己走了" in text and "又是空的" in text and "可能已经交上去了" in text, (say, text)
    told = r.hook("Stop")["systemMessage"]
    assert "网页自己走了" in told and "还没交" not in told and "还没按交表的按钮" not in told, told


def test_a_choice_that_loads_the_same_page_again(visit) -> None:
    """一选就把这一页重新装一遍的（选了国家才出城市）：不是走了，照样算填上了。"""
    r = visit("/again", "帮我把 {url} 填好，国家选法国，城市里昂")
    say, text = r.put_in('combobox "国家', "法国", "国家选法国")
    assert say == "allow" and "还是这一页" in text and "自己走了" not in text, (say, text)
    assert "left" not in [x["payload"] for x in Inbox.got if x["kind"] == "errand.step" and x["payload"]["do"] == "fill"][-1]
    assert r.put_in('textbox "城市', "里昂", "城市里昂")[0] == "allow" and [x["value"] for x in r.state["seen"].values()] == ["法国", "里昂"]


def test_what_the_page_made_of_a_value(visit) -> None:
    """格子只收 8 位，护照号被截短了：清单最前面写着填的是什么、网页留下的是什么，不算按他说的填的；总账里写网站上现在的，另记打进去的。只是隔开了、写法换了的不算改。"""
    r = visit("/cut", "帮我填 {url}，护照号码 EA1234567，手机号码 13800138000，姓名郑小满")
    n = len(Inbox.got)
    for cell, value in (("护照号码", "EA1234567"), ("手机号码", "13800138000"), ("姓名", "郑小满")):
        assert r.put_in(f'textbox "{cell}', value, value)[0] == "allow"
    done = [x["payload"] for x in Inbox.got[n:] if x["kind"] == "errand.step" and x["payload"]["state"] == "done"]
    assert [(p["value"], p.get("typed"), p["exact"]) for p in done] == [("EA123456", "EA1234567", False), ("138 0013 8000", None, True), ("郑小满", None, True)]
    say, why = r.click("提交")
    assert say == "ask" and why.split("\n")[1:3] == ["网页改了我填的 1 处：", why.split("\n")[2]] and "护照号码：填的是「EA1234567」，网页留下的是「EA123456」" in why.split("\n")[2], why
    assert "按你说的、记着的填的 2 处：" in why and "· 护照号码" not in why.split("按你说的")[1], why
