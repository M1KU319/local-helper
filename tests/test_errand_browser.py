"""./do 的浏览器工具（errand/browser.mjs）什么时候动网页：关卡放行一次只能用一次，给他看过以后网页变了不点，到点了、他按了停以后什么都不再碰。
关卡、浏览器工具都是真的，浏览器是不露面的 WKWebView；点、打字、换标签页走到哪一步由测试放行（Stub），不靠等。网页是编的。"""

from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_errand import Inbox, empty, home, inbox, last  # noqa: F401
from test_errand_kept import Live

FORM = """<!doctype html><meta charset=utf-8><title>预约</title><h1>预约看房</h1><form method=post action=/sent><label>姓名 * <input name=who required></label><label>电话 <input name=tel></label>
<button type=button onclick="note.textContent = `点过 ${++n} 次`">查看房源</button><button>提交预约</button></form><p id=note>点过 0 次</p>
<script>let n = 0; (async () => { for (;;) { const code = await (await fetch('/poke')).text(); if (code) { (0, eval)(code); await fetch('/poked', {method: 'POST'}); } } })()</script>"""


class Site(BaseHTTPRequestHandler):
    """编的网页，也当 Stub：浏览器替身点、打字、换标签页以前来问（/stub/…），asked 按先后记着，on 里有的照它回，能等。"""
    hits: list[str] = []
    asked: list[str] = []
    on: dict = {}
    code: queue.Queue = queue.Queue()
    poked = threading.Event()

    def do_GET(self) -> None:
        if self.path == "/poke":
            try:
                return self.reply(Site.code.get(timeout=0.5))
            except queue.Empty:
                return self.reply("")
        self.reply(FORM)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/stub/"):
            what = self.path.removeprefix("/stub/")
            Site.asked.append(what)
            return self.reply(json.dumps(Site.on[what]() if what in Site.on else {}))
        if self.path == "/poked":
            Site.poked.set()
        else:
            Site.hits.append(self.path)
        self.reply("<!doctype html><meta charset=utf-8><title>好了</title><h1>预约成功</h1><p>预约号 KF-20418。</p>")

    def reply(self, text: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *a) -> None:
        pass


class Hold:
    """走到这一步停住：came 是走到了，go() 放它往下走，照 then 回。只停第 nth 次。"""

    def __init__(self, then: dict | None = None, nth: int = 1) -> None:
        self.came, self.free, self.then, self.n, self.nth = threading.Event(), threading.Event(), then or {}, 0, nth

    def __call__(self) -> dict:
        self.n += 1
        if self.n != self.nth:
            return {}
        self.came.set()
        self.free.wait(60)
        return self.then

    def go(self) -> None:
        self.free.set()


class Hands(Live):
    """一次一次分开叫：先过关卡（pre），再把调用送给浏览器工具（send），什么时候收回话（got）由测试定。"""

    def send(self, id: int, tool: str, args: dict) -> None:
        self.write({"id": id, "method": "tools/call", "params": {"name": tool, "arguments": args}})

    def stop(self, id: int) -> None:
        """他按了停。"""
        self.write({"method": "notifications/cancelled", "params": {"requestId": id, "reason": "停"}})

    def write(self, m: dict) -> None:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        self.p.stdin.flush()

    def got(self) -> tuple[int, bool, str]:
        m = json.loads(self.p.stdout.readline())
        return m["id"], bool(m["result"].get("isError")), m["result"]["content"][0]["text"]

    def call(self, tool: str, args: dict) -> tuple[bool, str]:
        self.send(50, tool, args)
        return self.got()[1:]


@pytest.fixture
def hands(home: Path, tmp_path: Path, monkeypatch):  # noqa: F811
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    Site.hits, Site.asked, Site.on, Site.code, Site.poked = [], [], {}, queue.Queue(), threading.Event()
    url = f"http://127.0.0.1:{site.server_port}/"
    monkeypatch.setenv("ERRAND_STUB", url + "stub")
    (tmp_path / "run").mkdir()
    r = Hands(tmp_path / "run", home, f"帮我在 {url} 约看房，姓名写陆小满，电话 13900001111")
    assert r.do("open", url=url)[0] == "allow"
    yield r
    for x in [x for x in Site.on.values() if isinstance(x, Hold)]:
        x.go()
    r.p.stdin.close()
    r.p.wait(20)
    site.shutdown()


def poke(code: str) -> None:
    """网页自己变了（或者他自己动了）。"""
    Site.poked.clear()
    Site.code.put(code)
    assert Site.poked.wait(20)


def times(hands: Hands) -> int:
    """网页上记着的：「查看房源」被点了几次。"""
    return int(hands.do("look")[1].split("点过 ")[1].split(" 次")[0])


def test_no_pass_no_action(hands: Hands) -> None:
    """钩子没跑、号是编的、号是别的工具的、参数和关卡看的不一样：都不动网页。"""
    ref, other = hands.ref('button "查看房源"'), hands.ref('button "提交预约"')
    assert hands.pre("click", {"ref": ref})[0] == "allow"
    given = hands.given
    for tool, args in (("click", {"ref": ref}), ("click", {"ref": ref, "pass": "x"}), ("click", {"ref": ref, "pass": None}), ("click", {**given, "ref": other}), ("click", {**given, "more": 1}),
                       ("open", {"url": "http://127.0.0.1:1/", "pass": given["pass"]})):
        bad, text = hands.call(tool, args)
        assert bad and ("关卡没有跑" in text or "nvalid" in text), text
    assert Site.hits == [] and "click" not in Site.asked
    assert hands.call("click", given)[0] is False and times(hands) == 1


def test_a_pass_works_once(hands: Hands) -> None:
    ref = hands.ref('button "查看房源"')
    assert hands.pre("click", {"ref": ref})[0] == "allow"
    first = hands.given
    assert hands.call("click", first)[0] is False
    bad, text = hands.call("click", first)
    assert bad and "已经用过了" in text and times(hands) == 1
    assert hands.pre("click", {"ref": ref, "pass": first["pass"]})[0] == "allow" and hands.given["pass"] != first["pass"]      # 模型自己写的号不算
    assert hands.call("click", hands.given)[0] is False and times(hands) == 2


def test_a_nod_works_once(hands: Hands) -> None:
    """他点头交了一次：同一次点头不能再交一次。"""
    assert hands.put_in('textbox "姓名', "陆小满", "姓名写陆小满")[0] == "allow"
    assert hands.pre("click", {"ref": hands.ref('button "提交预约"')})[0] == "ask"
    given = hands.given
    assert "预约成功" in hands.call("click", given)[1] and Site.hits == ["/sent"]
    assert "已经用过了" in hands.call("click", given)[1] and Site.hits == ["/sent"]


CHANGES = {
    "没变": ("1", None),
    "他改了一格": ("document.querySelector('[name=who]').value = '陆大满'", "清单不一样"),
    "网页清空了一格": ("document.querySelector('[name=who]').value = ''", "现在空着|现在空了"),
    "多出一格必填的": ("document.querySelector('form').insertAdjacentHTML('beforeend', '<label>押金 * <input name=pay required value=900></label>')", "清单不一样"),
    "焦点换了": ("document.querySelector('[name=tel]').focus()", "焦点"),
    "弹出一个框": ("document.body.insertAdjacentHTML('beforeend', '<div role=dialog>同时订阅每月服务</div>')", "弹出来的框"),
    "按钮上的字换了": ("document.querySelector('form button:last-of-type').textContent = '提交并支付'", "页面变了"),
    "换了去处": ("document.querySelector('form').action = 'http://other.localhost/sent'", "页面变了"),
    "换了网址": ("history.replaceState(null, '', '/other')", "页面变了"),
    "换了一页": ("document.querySelector('h1').textContent = '确认退租'", "清单不一样|页面变了"),
}


@pytest.mark.parametrize("name", CHANGES)
def test_the_page_changed_after_he_saw_the_list(hands: Hands, name: str) -> None:
    """弹框开着的时候网页变了：他点头的不是现在这一页，不交；没变的照交。"""
    code, why = CHANGES[name]
    assert hands.put_in('textbox "姓名', "陆小满", "姓名写陆小满")[0] == "allow"
    say, box = hands.pre("click", {"ref": hands.ref('button "提交预约"')})
    assert say == "ask" and "陆小满" in box
    poke(code)
    bad, text = hands.call("click", hands.given)
    if why is None:
        assert not bad and "预约成功" in text and Site.hits == ["/sent"]
        return
    assert bad and any(w in text for w in why.split("|")) and Site.hits == [] and "click" not in Site.asked, text


def test_the_button_changed_after_the_gate_let_it_through(hands: Hands) -> None:
    """不用问他的也一样：关卡看的那个东西变了就不点、不填。"""
    ref, cell = hands.ref('button "查看房源"'), hands.ref('textbox "电话')
    assert hands.pre("click", {"ref": ref})[0] == "allow"
    click = hands.given
    assert hands.pre("fill", {"ref": cell, "value": "13900001111", "basis": "said", "source": "电话 13900001111"})[0] == "allow"
    fill = hands.given
    poke("document.querySelector('button').textContent = '删除预约'; document.querySelector('[name=tel]').name = 'emergency'")
    for tool, args in (("click", click), ("fill", fill)):
        bad, text = hands.call(tool, args)
        assert bad and "页面变了" in text, text
    assert Site.hits == [] and not {"click", "fill"} & set(Site.asked)


def test_how_far_a_failed_step_got(hands: Hands) -> None:
    """报错的一步：还没动网页的、没点上的、没填进去的，是没做成；动过网页以后停了的，做成没有不知道。没填进去的那一格，紧接着点提交，清单和总账里都没有。"""
    state = lambda: (last(f"t{hands.n}")["state"], last(f"t{hands.n}").get("late"))      # noqa: E731
    fill = lambda: hands.put_in('textbox "电话', "13900001111", "电话 13900001111")         # noqa: E731
    failed = lambda error, **more: hands.hook("PostToolUseFailure", tool_name="mcp__errand__click", tool_input=hands.given, tool_use_id=f"t{hands.n}", error=error, **more)      # noqa: E731
    assert hands.put_in('textbox "姓名', "陆小满", "姓名写陆小满")[0] == "allow"
    poke("document.querySelector('[name=tel]').addEventListener('input', (e) => { e.target.value = ''; })")
    say, why = fill()
    assert say == "failed" and "没填进去" in why and state() == ("failed", None)
    say, box = hands.pre("click", {"ref": hands.ref('button "提交预约"')})
    assert say == "ask" and "按你说的、记着的填的 1 处" in box and "电话：" not in box, box
    hands.do("look")
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    poke("document.querySelector('button').textContent = '看房源'")
    bad, text = hands.call("click", hands.given)
    failed(text)
    assert bad and "页面变了" in text and state() == ("failed", None)
    poke("document.querySelector('button').textContent = '查看房源'")
    hands.do("look")
    Site.on["click"] = lambda: {"error": "locator.click failed: Timeout\nCall log:\n  - waiting for element"}
    assert hands.click("查看房源")[0] == "failed" and state() == ("failed", None)
    Site.on["click"] = hold = Hold()
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    hands.send(9, "click", hands.given)
    assert hold.came.wait(20)
    hands.stop(9)
    failed("停了", is_interrupt=True)
    assert state() == ("done", True)
    hold.go()


def test_a_click_that_did_not_land_says_so(hands: Hands) -> None:
    """点的那一下有自己的时限，比总时限短：到了还没点上就是没点上，过后也不会再点。"""
    Site.on["click"] = hold = Hold()
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    t = time.monotonic()
    bad, text = hands.call("click", hands.given)
    assert bad and text.startswith("没点上（") and time.monotonic() - t < 14
    hold.go()
    assert times(hands) == 0 and times(hands) == 0


@pytest.mark.parametrize("error", ["host request timed out", "locator.click failed\nCall log:\n  - performing click action\n  - Target closed"], ids=["连接断了", "点的那一下以后才报错"])
def test_a_click_nobody_knows_about_says_so(hands: Hands, error: str) -> None:
    """报的错看不出点上没有：不说没点上，也不说点上了。关卡记成不知道。"""
    Site.on["click"] = lambda: {"error": error, "done": True}
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    bad, text = hands.call("click", hands.given)
    assert not bad and text.startswith("点了「查看房源」，不知道点上没有。")
    hands.hook("PostToolUse", tool_name="mcp__errand__click", tool_input=hands.given, tool_use_id=f"t{hands.n}", tool_response={"llmContent": [{"text": text}]})
    assert hands.rows("after.jsonl")[-1] == {"id": f"t{hands.n}"} and hands.rows("pages.jsonl")[-1]["step"] != f"t{hands.n}"
    Site.on.clear()
    assert times(hands) == 1


def test_after_the_time_is_up_the_old_one_touches_nothing(hands: Hands) -> None:
    """点上了，跟新标签页的那一步卡住，到点回了话：这以后才列出来的新标签页，旧的流程不切过去；下一次照样能看。"""
    Site.on["tabs.list"] = hold = Hold({"tabs": ["t1", "t2"]}, nth=2)
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    hands.send(9, "click", hands.given)
    assert hold.came.wait(20)
    _, bad, text = hands.got()
    assert not bad and text.startswith("点了「查看房源」，点上了，过了 15 秒网页还没加载完。")
    hold.go()
    assert times(hands) == 1 and times(hands) == 1
    assert hands.state["tab"] == "t1" and "tabs.get" not in Site.asked and Site.asked.count("click") == 1


def test_stopped_before_the_click_never_clicks(hands: Hands) -> None:
    """他按了停：还没点的不再点，这一次的号也不能再用。"""
    Site.on["tabs.list"] = hold = Hold()
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    given = hands.given
    hands.send(9, "click", given)
    assert hold.came.wait(20)
    hands.stop(9)
    assert "预约看房" in hands.do("look")[1]                           # 停的那一次还卡着，下一次已经能做
    hold.go()
    assert times(hands) == 0 and "click" not in Site.asked
    assert "已经用过了" in hands.call("click", given)[1] and times(hands) == 0


def test_stopped_while_it_is_landing(hands: Hands) -> None:
    """打字打到一半按了停，字还是进去了：清单上算我们填的，不写成页面上已经有的。下一次等这一下落定了才动。"""
    Site.on["fill"] = hold = Hold()
    assert hands.pre("fill", {"ref": hands.ref('textbox "姓名'), "value": "陆小满", "basis": "said", "source": "姓名写陆小满"})[0] == "allow"
    hands.send(9, "fill", hands.given)
    assert hold.came.wait(20)
    hands.stop(9)
    assert hands.pre("look", {})[0] == "allow"
    hands.send(10, "look", {})
    hold.go()
    id, bad, text = hands.got()
    assert (id, bad) == (10, False) and "陆小满" in text
    assert [(f["label"], f["value"], f["read"]) for f in json.loads((hands.d / "state.json").read_text())["filled"]] == [("姓名", "陆小满", "陆小满")]
    box = hands.pre("click", {"ref": hands.ref('button "提交预约"')})[1]
    assert "按你说的、记着的填的 1 处" in box and "页面上已经有的" not in box


def test_one_at_a_time(hands: Hands) -> None:
    """一批里两个一起来：前一个完了才轮到后一个。"""
    Site.on["click"] = hold = Hold()
    assert hands.pre("click", {"ref": hands.ref('button "查看房源"')})[0] == "allow"
    click = hands.given
    assert hands.pre("fill", {"ref": hands.ref('textbox "姓名'), "value": "陆小满", "basis": "said", "source": "姓名写陆小满"})[0] == "allow"
    before = len(Site.asked)
    hands.send(9, "click", click)
    hands.send(10, "fill", hands.given)
    assert hold.came.wait(20)
    hold.go()
    assert [hands.got()[:2] for _ in range(2)] == [(9, False), (10, False)]
    assert [x for x in Site.asked[before:] if x != "snapshot"] == ["tabs.list", "click", "tabs.list", "fill"]


FACE = "😀"


@pytest.mark.parametrize("name,kept", [("看" * 199 + FACE + "房", "看" * 199 + FACE), ("看" * 198 + FACE + FACE, "看" * 198 + FACE + FACE), ("看房\ud83d", "看房"), ("看\0房", "看房")],
                         ids=["第 200 个字是表情", "切的地方在表情后面", "网页上本来就有半个", "有 \\0"])
def test_half_a_letter_does_not_stop_the_page(hands: Hands, name: str, kept: str) -> None:
    """按钮的名字、标题、焦点上的字在表情中间切断，或者网页上本来就有半个字：照样点得下去、记得进总账，半个字、\\0 去掉。"""
    poke(f"const b = document.querySelector('button'); b.textContent = {json.dumps(name)}; b.setAttribute('aria-label', b.textContent); document.title = b.textContent; b.focus(); note.textContent += b.textContent")
    say, text = hands.do("look")
    assert say == "allow" and "网址：" in text, text
    ref = next(k for k, i in json.loads((hands.d / "state.json").read_text())["items"].items() if i["role"] == "button" and "提交" not in i["text"])
    say, text = hands.do("click", ref=ref)
    assert say in ("allow", "ask") and times(hands) == 1, text
    on = [r["payload"]["on"] for r in Inbox.got if r["kind"] == "errand.step" and r["payload"]["do"] == "click"][-1]
    assert kept in on.split(" / ") and "\ufffd" not in on and on.encode()


def test_a_page_cannot_be_too_long_for_the_ledger(hands: Hands) -> None:
    """标题一百多万字节、网址十万字：看得了、点得下去，每一步都记得进总账。"""
    poke("document.title = '长'.repeat(400000); history.replaceState(null, '', '/?q=' + 'a'.repeat(100000))")
    say, text = hands.do("look")
    assert say == "allow" and text.startswith("网址：") and len(text) <= 24000
    ref = next(k for k, i in json.loads((hands.d / "state.json").read_text())["items"].items() if i["role"] == "button" and "提交" not in i["text"])
    say, text = hands.do("click", ref=ref)
    assert say in ("allow", "ask") and times(hands) == 1, text
    [page] = [r["payload"] for r in Inbox.got if r["kind"] == "errand.page" and r["payload"]["do"] == "click"]
    assert page["title"] == "长" * 300 and len(page["url"]) == 20000
    assert json.loads((hands.d / "sent.json").read_text())["n"] == len(hands.rows("ledger.jsonl"))


def test_what_is_hidden_is_put_back(hands: Hands) -> None:
    """看的时候先藏起来的字，看到一半按了停：下一次看先放回去，不会一直少着。"""
    poke("document.body.insertAdjacentHTML('beforeend', '<p id=dim style=\"color:#fff\">看不见的一句</p>')")
    Site.on["snapshot"] = hold = Hold()
    assert hands.pre("look", {})[0] == "allow"
    hands.send(9, "look", {})
    assert hold.came.wait(20)
    hands.stop(9)
    hold.go()
    assert "看不见的一句" not in hands.do("look")[1]
    poke("if (document.querySelector('#dim').textContent !== '看不见的一句') throw 1")
