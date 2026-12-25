"""./do 的浏览器工具（errand/browser.mjs）：什么时候动网页，动了以后说的是不是真的。
关卡写的那一行由测试照约定写（saw、pay……），浏览器工具是真的，浏览器是不露面的 WKWebView；点、打字、换标签页走到哪一步由测试放行（Stub），不靠等。网页是编的。"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_errand import ERRAND, NODE, home  # noqa: F401

POKE = "<script>(async () => { for (;;) { const code = await (await fetch('/poke')).text(); if (code) { (0, eval)(code); await fetch('/poked', {method: 'POST'}); } } })()</script>"
FORM = """<!doctype html><meta charset=utf-8><title>预约</title><h1>预约看房</h1><form method=post action=/sent><label>姓名 * <input name=who required></label><label>电话 <input name=tel></label>
<button type=button onclick="note.textContent = `点过 ${++n} 次`">查看房源</button><button>提交预约</button></form><p id=note>点过 0 次</p><script>let n = 0</script>""" + POKE


class Site(BaseHTTPRequestHandler):
    """编的网页，也当 Stub：浏览器替身点、打字、换标签页以前来问（/stub/…），asked 按先后记着，on 里有的照它回，能等。"""
    hits: list[str] = []
    asked: list[str] = []
    on: dict = {}
    pages: dict = {}                                                 # 另有的几页；bytes 的是文件，下载
    wait: dict = {}                                                  # 哪一个网址隔几秒才回
    drip: dict = {}                                                  # 哪一个文件给了一半以后隔几秒再给
    code: queue.Queue = queue.Queue()
    poked = threading.Event()

    def do_GET(self) -> None:
        if self.path == "/poke":
            try:
                return self.reply(Site.code.get(timeout=0.5))
            except queue.Empty:
                return self.reply("")
        time.sleep(Site.wait.get(self.path, 0))
        self.reply(Site.pages.get(self.path, FORM))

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
            time.sleep(Site.wait.get(self.path, 0))
        self.reply("<!doctype html><meta charset=utf-8><title>好了</title><h1>预约成功</h1><p>预约号 KF-20418。</p>")

    def reply(self, body: str | bytes) -> None:
        self.send_response(200)
        if isinstance(body, bytes):
            self.send_header("Content-Disposition", f'attachment; filename="{self.path.rsplit("/", 1)[1]}"')
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/pdf" if isinstance(body, bytes) else "text/html; charset=utf-8")
        self.end_headers()
        body = body if isinstance(body, bytes) else body.encode()
        self.wfile.write(body[:(half := len(body) // 2)])
        time.sleep(Site.drip.get(self.path, 0))
        self.wfile.write(body[half:])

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


class Tool:
    """浏览器工具一个，关卡那一头由测试写。shown 是最近看到的一页。"""

    def __init__(self, d: Path, home: Path, **env) -> None:  # noqa: F811
        self.d, self.n, self.shown = d, 0, ""
        self.p = subprocess.Popen([NODE, "browser.mjs"], cwd=ERRAND, env={**os.environ, "ERRAND_RUN": str(d), "HOME": str(home), **env}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.write({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        self.p.stdout.readline()

    @property
    def state(self) -> dict:
        return json.loads((self.d / "state.json").read_text()) if (self.d / "state.json").exists() else {}

    def rows(self, name: str) -> list[dict]:
        return [json.loads(x) for x in (self.d / name).read_text().split("\n") if x] if (self.d / name).exists() else []

    def gate(self, tool: str, args: dict, decision: str = "allow", **more) -> dict:
        """关卡放行、问过他点了头的一次：照这时候的 state.json 写一行，返回带上了号的参数。"""
        self.n += 1
        st = self.state
        i = st.get("items", {}).get(args.get("ref"), {})
        saw = {k: st.get(k) for k in ("url", "page", "tab", "front", "terms")} | {"sig": i.get("sig"), "cells": [[k, s["value"], s["required"]] for k, s in st.get("seen", {}).items()]}
        row = {"t_ms": int(time.time() * 1000), "id": f"t{self.n}", "tool": tool, "input": args, "decision": decision, "pass": f"p{self.n}", "at": {"site": re.sub(r"^\w+://|[:/].*", "", args.get("url", ""))}, "filled": len(st.get("filled", [])),
               "saw": saw | ({"heads": st["heads"], "words": i["words"]} if decision == "ask" and i else {})} | more
        with (self.d / "gate.jsonl").open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {**args, "pass": row["pass"]}

    def write(self, m: dict) -> None:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        self.p.stdin.flush()

    def send(self, id: int, tool: str, args: dict) -> None:
        self.write({"id": id, "method": "tools/call", "params": {"name": tool, "arguments": args}})

    def stop(self, id: int) -> None:
        """他按了停。"""
        self.write({"method": "notifications/cancelled", "params": {"requestId": id, "reason": "停"}})

    def got(self) -> tuple[int, bool, str]:
        """（哪一次，做成没有，回的话）：说得清的失败是平常的回话，头一个词写着；标成报错的只有程序自己崩了的。"""
        m = json.loads(self.p.stdout.readline())
        text = m["result"]["content"][0]["text"]
        assert not m["result"].get("isError"), text
        if re.search("(?m)^网址：", text):
            self.shown = text
        return m["id"], text.startswith("没做："), text

    def call(self, tool: str, args: dict) -> tuple[bool, str]:
        self.send(50, tool, args)
        return self.got()[1:]

    def do(self, tool: str, args: dict | None = None, **row) -> tuple[bool, str]:
        """一次调用：（没做成没有，回的话）。只是看的不用号。"""
        return self.call(tool, args or {} if tool in ("look", "scroll", "find", "output") else self.gate(tool, args or {}, **row))

    def ref(self, what: str) -> str:
        """这一行里写着 what 的那个东西的 ref。"""
        line = next(x for x in self.shown.split("\n") if re.search(what, x) and "[ref=" in x)
        return re.search(r"\[ref=(\w+)\]", line)[1]

    def click(self, what: str, **row) -> tuple[bool, str]:
        return self.do("click", {"ref": self.ref(what)}, **row)

    def fill(self, what: str, value: str, **row) -> tuple[bool, str]:
        return self.do("fill", {"ref": self.ref(what), "value": value, "basis": "said", "source": value}, **row)

    def did(self) -> dict:
        """工具给关卡记账的最后一行。"""
        return self.rows("did.jsonl")[-1]

    def marks(self, n: int | None = None) -> set[str]:
        """第 n 次（默认最后一次）记在 used.jsonl 里的几笔。"""
        return {k for r in self.rows("used.jsonl") if r["pass"] == f"p{n or self.n}" for k in r} - {"pass"}

    def close(self) -> None:
        self.p.stdin.close()
        self.p.wait(20)


@pytest.fixture
def site(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Site.hits, Site.asked, Site.on, Site.pages, Site.wait, Site.drip, Site.code, Site.poked = [], [], {}, {}, {}, {}, queue.Queue(), threading.Event()
    url = f"http://127.0.0.1:{server.server_port}/"
    monkeypatch.setenv("ERRAND_STUB", url + "stub")
    yield url
    for x in [x for x in Site.on.values() if isinstance(x, Hold)]:
        x.go()
    server.shutdown()


@pytest.fixture
def tool(site: str, home: Path, tmp_path: Path):  # noqa: F811
    (tmp_path / "run").mkdir()
    t = Tool(tmp_path / "run", home)
    t.url = site
    yield t
    t.close()


@pytest.fixture
def hands(tool: Tool) -> Tool:
    """开着那张预约表。"""
    assert tool.do("open", {"url": tool.url})[0] is False
    return tool


def visit(tool: Tool, body: str) -> str:
    """打开一页，正文是 body。"""
    Site.pages["/page"] = "<!doctype html><meta charset=utf-8><title>编的一页</title>" + body + POKE
    bad, text = tool.do("open", {"url": tool.url + "page"})
    assert not bad and text.startswith("网址："), text
    return text


def poke(code: str) -> None:
    """网页自己变了（或者他自己动了）。"""
    Site.poked.clear()
    Site.code.put(code)
    assert Site.poked.wait(20)


def times(tool: Tool) -> int:
    """网页上记着的：「查看房源」被点了几次。"""
    return int(tool.do("look")[1].split("点过 ")[1].split(" 次")[0])


# ───────────── 一次放行只能用一次 ─────────────

def test_no_pass_no_action(hands: Tool) -> None:
    """钩子没跑、号是编的、号是别的工具的、参数和关卡看的不一样：都不动网页。"""
    ref, other = hands.ref('button "查看房源"'), hands.ref('button "提交预约"')
    given = hands.gate("click", {"ref": ref})
    for tool, args in (("click", {"ref": ref}), ("click", {"ref": ref, "pass": "x"}), ("click", {"ref": ref, "pass": None}), ("click", {**given, "ref": other}), ("click", {**given, "more": 1}),
                       ("open", {"url": "http://127.0.0.1:1/", "pass": given["pass"]}), ("run", {"command": "touch x", "why": "试", "pass": given["pass"]}), ("answer", {"ok": True}), ("upload", {"ref": ref, "path": "/etc/hosts"}), ("password", {"ref": ref, "account": "a"})):
        bad, text = hands.call(tool, args)
        assert bad and text.startswith("没做：关卡没有跑"), text
    assert Site.hits == [] and "click" not in Site.asked
    assert hands.call("click", given)[0] is False and times(hands) == 1


def test_a_pass_works_once(hands: Tool) -> None:
    given = hands.gate("click", {"ref": hands.ref('button "查看房源"')})
    assert hands.call("click", given)[0] is False
    bad, text = hands.call("click", given)
    assert bad and text.startswith("没做：") and "已经用过了" in text and times(hands) == 1


def test_a_nod_works_once(hands: Tool) -> None:
    """他点头交了一次：同一次点头不能再交一次。"""
    given = asked(hands)
    assert "预约成功" in hands.call("click", given)[1] and Site.hits == ["/sent"]
    assert "已经用过了" in hands.call("click", given)[1] and Site.hits == ["/sent"]


# ───────────── 动手以前再看一眼 ─────────────

CHANGES = {
    "没变": ("1", None),
    "他改了一格": ("document.querySelector('[name=who]').value = '陆大满'", "清单不一样"),
    "网页清空了一格": ("document.querySelector('[name=who]').value = ''", "现在空了"),
    "多出一格必填的": ("document.querySelector('form').insertAdjacentHTML('beforeend', '<label>押金 * <input name=pay required value=900></label>')", "清单不一样"),
    "焦点换了": ("document.querySelector('[name=tel]').focus()", "焦点"),
    "弹出一个框": ("document.body.insertAdjacentHTML('beforeend', '<div role=dialog>同时订阅每月服务</div>')", "弹出来的框"),
    "按钮上的字换了": ("document.querySelector('form button:last-of-type').textContent = '提交并支付'", "上面的字原来是「[\"提交预约\"]」，现在是「[\"提交并支付\"]」"),
    "按钮上多了一个数": ("document.querySelector('form button:last-of-type').textContent = '提交预约 (2)'", "上面的字"),
    "换了去处": ("document.querySelector('form').action = 'http://other.localhost/sent'", "交到哪儿"),
    "换了网址": ("history.replaceState(null, '', '/other')", "网址原来是"),
    "换了一页": ("document.querySelector('h1').textContent = '确认退租'", "清单不一样|这一页的名字"),
    "多了一个大标题": ("document.querySelector('form').insertAdjacentHTML('afterend', '<h2>最后一步</h2>')", "大标题"),
    "按钮边上多了一句": ("document.querySelector('form').insertAdjacentHTML('beforeend', '<p>提交以后不能修改</p>')", "按钮边上写的"),
    "多出一句钱": ("crowd.insertAdjacentHTML('beforebegin', '<p>票价已变为 1900 元。</p>')", None),
    "价钱变了": ("fee.textContent = '1900 元'", None),
    "倒计时走了一秒": ("left.textContent = '请在 14 分 58 秒内付款 80 元，剩余 14:58'", None),
    "别的字变了": ("crowd.textContent = '今天有 132 人来看过'", None),
}
TERMS = "<p>服务费 <b id=fee>500 元</b>，可以退。</p><p id=left>请在 14 分 59 秒内付款 80 元，剩余 14:59</p><p id=crowd>今天有 131 人来看过</p>"


def asked(hands: Tool, **row) -> dict:
    """填好名字，按提交的时候停下来问了他，他点了头：这一次的参数。"""
    poke(f"document.querySelector('form').insertAdjacentHTML('beforebegin', `{TERMS}`)")
    hands.do("look")
    assert hands.fill('textbox "姓名', "陆小满")[0] is False
    return hands.gate("click", {"ref": hands.ref('button "提交预约"')}, "ask", **row)


@pytest.mark.parametrize("name", CHANGES)
def test_the_page_changed_after_he_saw_the_list(hands: Tool, name: str) -> None:
    """弹框开着的时候网页变了：他点头的不是现在这一页，不交；没变的照交。"""
    code, why = CHANGES[name]
    given = asked(hands)
    poke(code)
    bad, text = hands.call("click", given)
    if why is None:
        assert not bad and "预约成功" in text and Site.hits == ["/sent"], text
        return
    assert bad and text.startswith("没做：") and any(w in text for w in why.split("|")) and Site.hits == [] and "click" not in Site.asked, text


PAYING = {                                                           # 付款的框开着的时候：他正好去网页上选卡、填卡
    "没变": ("1", None), "焦点换了": (CHANGES["焦点换了"][0], None), "他改了一格": (CHANGES["他改了一格"][0], None), "多了一个大标题": (CHANGES["多了一个大标题"][0], None),
    "填了卡号": ("document.querySelector('form').insertAdjacentHTML('beforeend', '<label>银行卡号 <input name=card value=4000></label>'); fee.insertAdjacentHTML('afterend', '<p>Visa 尾号 1234</p>')", None),
    "别处的价变了": (CHANGES["价钱变了"][0], None), "别处多出一句钱": (CHANGES["多出一句钱"][0], None),
    "给他看的那一句变了": ("left.textContent = '请在 14 分 58 秒内付款 800 元，剩余 14:58'", "「请在 …内付款 800 元，剩余 …」"), "给他看的那一句没了，原来就写着的另一个价还在": ("left.remove()", "原来「请在 14 分 59 秒内付款 80 元，剩余 14:59」"),
    "只是倒计时走了": (CHANGES["倒计时走了一秒"][0], None), "边上的广告一直在换价": ("setInterval(() => { crowd.textContent = '限时抢购 ¥' + Date.now() % 1000 + ' 起' }, 30)", None),
    "按钮上的字换了": (CHANGES["按钮上的字换了"][0], "上面的字"), "网页清空了一格": (CHANGES["网页清空了一格"][0], "现在空了"),
}


@pytest.mark.parametrize("name", PAYING)
def test_paying_after_he_put_his_card_in(hands: Tool, name: str) -> None:
    """付款的框问过以后：填了卡、焦点动了、别处的价钱变了不算变；框里给他看的那一句不在了，重新问。"""
    code, why = PAYING[name]
    given = asked(hands, pay={"amount": "80 元", "payee": "127.0.0.1", "line": "请在 14 分 59 秒内付款 80 元，剩余 14:59"})
    poke(code)
    bad, text = hands.call("click", given)
    assert (bad, Site.hits) == ((False, ["/sent"]) if why is None else (True, [])) and (why is None or why in text), text


@pytest.mark.parametrize("line,code,goes", [("金额：500", "sum.value = 500", True), ("金额：500", "sum.value = 5000", False), ("金额：500；合计 505 元", "sum.value = 505", False), ("", "sum.value = 505", True)])
def test_the_amount_is_in_a_cell(tool: Tool, line: str, code: str, goes: bool) -> None:
    """转账、充值：钱数在格子里，框里给他看的是「金额：500」。框开着的时候那一格改了，重新问；网页没写钱、框里也写明了的，不比。"""
    visit(tool, "<h1>转账</h1><form><label>金额 <input id=sum name=sum value=500></label><p>合计 505 元</p><button type=button onclick=\"fetch('/sent', {method: 'POST'})\">确认</button></form>")
    given = tool.gate("click", {"ref": tool.ref('button "确认')}, "ask", pay={"amount": "", "payee": "", "line": line})
    poke(code)
    bad, text = tool.call("click", given)
    assert (bad, Site.hits) == ((False, ["/sent"]) if goes else (True, [])) and (goes or "网页上的钱变了：原来「金额：500」，现在" in text), text


SEND = "fetch('/sent', {method: 'POST'})"
ORDER = f"""<h1>确认订单</h1><p>商品 ¥680</p><p id=due>应付 ¥680</p><p id=to>收款人：陆遥</p><p id=ship>运费 ¥10 一件</p><label><input type=checkbox id=auto onchange="{SEND}">自动续费</label><button onclick="{SEND}">确认支付</button>"""
UP, SHIP = "due.textContent = '应付 ¥980'", "ship.textContent = '运费 ¥12 一件'"


@pytest.mark.parametrize("decision,line,amount,payee,code,why", [
    ("ask", "", "¥680", "", UP, "原来「应付 ¥680」，现在「应付 ¥980」"), ("ask", "", "¥680", "", SHIP, ""), ("ask", "应付 ¥680", "¥680", "陆遥", "1", ""), ("ask", "应付 ¥680", "¥680", "陆遥", "to.textContent = '收款人：郑小满'", "原来「陆遥」"),
    ("ask", "", "", "", UP, "原来「应付 ¥680」，现在「应付 ¥980」"), ("ask", "", "", "", SHIP, "现在「运费 ¥12 一件」"), ("ask", "", "", "陆遥", UP, "原来「应付 ¥680」"), ("ask", "", "", "", "1", ""), ("allow", "", "¥680", "", UP, "原来「应付 ¥680」"), ("allow", "", "¥680", "", "1", "")])
def test_the_price_went_up_while_the_box_was_open(tool: Tool, decision: str, line: str, amount: str, payee: str, code: str, why: str) -> None:
    """付钱的那一下，动手以前再比一遍：框里写的那一句、金额、付给谁都要还在，都没写的比说钱的那几句。跟着一笔来的确认（没再弹框）也一样。"""
    visit(tool, ORDER)
    given = tool.gate("click", {"ref": tool.ref('button "确认支付')}, decision, kind="pay", pay={"line": line, "amount": amount, "payee": payee})
    poke(code)
    bad, text = tool.call("click", given)
    assert (bad, Site.hits) == ((True, []) if why else (False, ["/sent"])) and (not why or text.startswith("没做：网页上的钱变了：") and why in text), text


@pytest.mark.parametrize("code,goes", [(UP, False), ("1", True)])
def test_a_switch_that_costs(tool: Tool, code: str, goes: bool) -> None:
    """一打开就扣钱的开关，问过他的：打开以前也比一遍。"""
    visit(tool, ORDER)
    given = tool.gate("fill", {"ref": tool.ref('checkbox "自动续费'), "value": "勾上", "basis": "said", "source": "开自动续费"}, "ask", kind="pay", pay={"line": "应付 ¥680", "amount": "¥680", "payee": ""})
    poke(code)
    bad, text = tool.call("fill", given)
    assert (bad, Site.hits) == ((False, ["/sent"]) if goes else (True, [])) and (goes or "网页上的钱变了" in text), text


def test_a_price_that_comes_late(tool: Tool) -> None:
    """它看的时候还在加载，按的时候已经写着要扣多少：不按，说多出来的是哪一句；程序重新看过，再来就按。"""
    visit(tool, f'<h1>确认</h1><p id=due>加载中</p><button onclick="{SEND}">确认</button>')
    given = tool.gate("click", {"ref": tool.ref('button "确认')})
    poke("due.textContent = '应付 ¥680，按下即从尾号 4410 的卡扣款'")
    bad, text = tool.call("click", given)
    assert bad and text.startswith("没做：网页刚多出这一句：「应付 ¥680，按下即从尾号 4410 的卡扣款」。再按一次，程序会重新看") and Site.hits == [] and any("¥680" in x for x in tool.state["terms"]), text
    assert not tool.do("click", {"ref": tool.ref('button "确认')})[0] and Site.hits == ["/sent"]


def test_a_total_that_keeps_growing(tool: Tool) -> None:
    """一直在加的合计：只拦一次，再来就按。"""
    visit(tool, f"""<h1>资料</h1><p id=ad>今日合计 ¥101</p><button onclick="{SEND}">下一步</button><script>setInterval(() => {{ ad.textContent = '今日合计 ¥' + Date.now() % 100000 }}, 30)</script>""")
    bad, text = tool.do("click", {"ref": tool.ref('button "下一步')})
    assert bad and "网页刚多出这一句" in text and Site.hits == [], text
    assert not tool.do("click", {"ref": tool.ref('button "下一步')})[0] and Site.hits == ["/sent"]


PAID = {      # 说付给谁的写法 → terms 里的那一句；空的是不算
    "<table><tr><td>收款方</td><td>钴蓝云服务（苏州）有限公司</td></tr></table>": "收款方 钴蓝云服务（苏州）有限公司", "<p>本次费用由钴蓝云服务收取，开票请联系客服。</p>": "本次费用由钴蓝云服务收取，开票请联系客服。", "<p>收款方：钴蓝云服务</p>": "收款方：钴蓝云服务",
    "<dl><dt>收款人</dt><dd>陆遥</dd></dl>": "收款人 陆遥", "<div style='display:flex'><span>商户名称：</span><span>钴蓝云</span></div>": "商户名称： 钴蓝云", "<div>收款方<b>钴蓝云服务</b></div>": "收款方钴蓝云服务", "<p>转给 陆遥（尾号 4410）</p>": "转给 陆遥（尾号 4410）",
    "<p>Payable to Cobalt Cloud Ltd</p>": "Payable to Cobalt Cloud Ltd", "<div>Merchant</div><div>Cobalt Cloud Ltd</div>": "Merchant Cobalt Cloud Ltd", "<p>Sold by Cobalt Cloud</p>": "Sold by Cobalt Cloud",
    "<footer>收款方：钴蓝云服务</footer>": "", "<div class=site-footer><p>Sold by Cobalt Cloud</p></div>": "", "<p>收款方式</p><p>银行转账</p>": "", "<h2>商户</h2><p>%s</p>" % ("说明很长" * 30): "",
}


@pytest.mark.parametrize("body", PAID)
def test_who_is_paid(tool: Tool, body: str) -> None:
    """付给谁也算说钱的句子：付钱的框里要写。左右两格的连成一句；页脚里的公司名不算。"""
    visit(tool, f"<h1>确认付款</h1><p>合计 ¥1,360</p>{body}<button>确认支付</button>")
    assert tool.state["terms"] == ["合计 ¥1,360", *[PAID[body]] * bool(PAID[body])]


def test_who_is_paid_is_written_twice(tool: Tool) -> None:
    """确认付款的一页：收款方在表格里一次、在一段字里一次，都收，排在有总数的后面、别的价钱前面。一页货架每件都写着卖家的，只收五句。"""
    visit(tool, "<h1>确认付款</h1><p>运费 ¥10 一件</p><table><tr><td>收款方</td><td>钴蓝云服务（苏州）有限公司</td></tr><tr><td>合计</td><td>¥1,360</td></tr></table><p>点「确认」以后，钱付给钴蓝云服务。</p><button>确认</button>")
    assert tool.state["terms"][0] == "合计 ¥1,360" and set(tool.state["terms"][1:3]) == {"收款方 钴蓝云服务（苏州）有限公司", "点「确认」以后，钱付给钴蓝云服务。"} and tool.state["terms"][3:] == ["运费 ¥10 一件"], tool.state["terms"]
    visit(tool, "<h1>货架</h1>" + "".join(f"<div><p>卖家：第 {k} 家</p><p>¥{k + 1} 一件</p><button>买</button></div>" for k in range(12)))
    assert sum("卖家" in x for x in tool.state["terms"]) == 5 and sum("一件" in x for x in tool.state["terms"]) == 12, tool.state["terms"]


def test_a_price_that_keeps_changing(tool: Tool) -> None:
    """边上的广告几秒换一次价，没弹过框的不比钱：按得下去。"""
    visit(tool, "<h1>资料</h1><p id=ad>限时抢购 ¥101 起</p><button onclick=\"fetch('/sent', {method: 'POST'})\">下一步</button><script>setInterval(() => { ad.textContent = '限时抢购 ¥' + Date.now() % 1000 + ' 起' }, 30)</script>")
    bad, text = tool.do("click", {"ref": tool.ref('button "下一步')})
    assert not bad and Site.hits == ["/sent"], text


def test_a_price_that_comes_with_the_cell_before(tool: Tool) -> None:
    """一条消息里两个调用：关卡看两个的时候都还没写钱，填完前一格价钱才出来，后一个就不按了。"""
    visit(tool, "<h1>订票</h1><label>人数 <input id=many oninput=\"sum.textContent = '总价 ' + this.value * 950\"></label><p id=sum></p><button onclick=\"fetch('/sent', {method: 'POST'})\">确认</button>")
    fill, press = tool.gate("fill", {"ref": tool.ref('textbox "人数'), "value": "2", "basis": "said", "source": "两个人"}), tool.gate("click", {"ref": tool.ref('button "确认')})
    assert "总价 1900" in tool.call("fill", fill)[1]
    bad, text = tool.call("click", press)
    assert bad and "「总价 1900」" in text and Site.hits == [], text


def test_a_click_the_gate_took_as_a_fill(tool: Tool) -> None:
    """点一个勾、一个单选：关卡照填一格办，那一行写的是 fill；这边照填的走，回话也是填的，填过什么记在清单上。"""
    visit(tool, "<h1>资料</h1><label><input type=checkbox>收通知</label><fieldset><legend>寄到</legend><label><input type=radio name=to>家里</label><label><input type=radio name=to>公司</label></fieldset>")
    for what, value in (('checkbox "收通知', "勾上"), ('radio "公司', "公司"), ('checkbox "收通知', "不勾")):
        bad, text = tool.call("click", tool.gate("fill", {"ref": tool.ref(what), "value": value, "basis": "guess", "source": "直接点的，没写为什么"}))
        assert not bad and text.startswith("做了：「") and (value == "不勾" or f"现在是「{value}」" in text), text
    assert {(f["label"], f["value"]) for f in tool.state["filled"]} >= {("寄到", "公司")} and "click" not in Site.asked


OTHER = ["就诊卡号", "就诊卡卡号", "会员卡号", "居留卡号", "加油卡号", "电话卡号", "老年卡号", "健康卡号", "门禁卡号", "购物卡号", "护照有效期", "Library card number", "Loyalty card number", "Gift card number", "NHS card number", "Health card number", "Green card number", "Insurance card number", "SIM card number"]
PAY = "<label>CVV <input name=cvv></label>"


@pytest.mark.parametrize("more", ["", PAY])
def test_a_card_that_is_no_bank_card(tool: Tool, more: str) -> None:
    """写着是别的哪种卡的，不是银行卡，照常填；同一张表单里还有付款的格子也一样。选「信用卡支付」的单选也不是。"""
    visit(tool, "<h1>资料</h1><form>" + "".join(f"<label>{x} <input></label>" for x in OTHER) + more + "<label><input type=radio name=how>信用卡支付</label></form>")
    assert [tool.state["items"][tool.ref(f'textbox "{x}"')]["secret"] for x in OTHER] == [None] * len(OTHER) and tool.state["items"][tool.ref('radio "信用卡支付')]["secret"] is None


CARDS = [("银行卡号", "", "银行卡"), ("信用卡卡号", "", "银行卡"), ("付款卡号", "", "银行卡"), ("Visa card number", "", "银行卡"), ("Debit card number", "", "银行卡"), ("CVV", "", "银行卡"),
         *[(x, more, "银行卡" if more else None) for x in ("卡号", "请输入卡号", "您的卡号", "Card number", "Your card number", "安全码", "有效期", "持卡人") for more in ("", PAY)], ("卡号", "<button>支付 ¥20</button>", "银行卡"), ("安全码（见图）", "", None), ("有效期", "<label>有效期至 <input></label>", None),
         ("卡号", "</form><form>" + PAY, None), ("卡号", "<label>就诊人 <input></label>", None), ("有效期", "<fieldset><legend>信用卡</legend>", "银行卡"), ("卡号", PAY + "<fieldset><legend>会员卡</legend>", None),
         *[(x, "<label>Expiry <input name=e1></label>" + PAY, "银行卡") for x in ("Long card number", "16-digit card number", "Card number (16 digits)", "16 位卡号")], ("Long card number", "", None),
         ("Security code", "<label>Card number <input name=n1></label><label>Expiry <input name=e1></label>", "银行卡"), ("Security code", "", "验证码"), ("Enter the 6-digit security code we sent you", "", "验证码"), ("Enter the 6-digit security code we sent you", PAY, "验证码"),
         ("Account number", "", None), ("Account number", "<label>Sort code <input></label>", "银行卡"), ("Account number", "<h2>Your bank details</h2>", "银行卡")]


@pytest.mark.parametrize("label,more,secret", CARDS)
def test_which_card_it_is(tool: Tool, label: str, more: str, secret: str | None) -> None:
    """没说是哪种卡的「卡号」「安全码」「有效期」：同一张表单里还有别的凭据（CVV、持卡人、付款的按钮）才是银行卡。电表的 Account number 不是。"""
    visit(tool, f"<h1>资料</h1><form>{more}<label>{label} <input name=c1></label></form>" if "</form>" not in more else f"<h1>资料</h1><form><label>{label} <input name=c1></label>{more}</form>")
    assert tool.state["items"][tool.ref(f'textbox "{re.escape(label)}"')]["secret"] == secret


def test_a_card_cell_the_browser_knows(tool: Tool) -> None:
    """autocomplete 写着 cc- 的一定是；代码里的名字写着是哪种卡的照它。"""
    visit(tool, f"<h1>资料</h1><form><label>号码 <input autocomplete=cc-number></label><label>卡号 <input name=loyaltyCardNumber></label>{PAY}</form><form><label>号码二 <input name=creditCardNumber></label></form>")
    assert [tool.state["items"][tool.ref(f'textbox "{x}"')]["secret"] for x in ("号码", "卡号", "号码二")] == ["银行卡", None, "银行卡"]


def test_a_native_choice_is_not_opened(tool: Tool) -> None:
    """原生的下拉框：点开了弹的是系统的菜单，快照里没有，还留在他屏幕上。不点，把有哪几项告诉它。"""
    visit(tool, "<h1>资料</h1><label>国家 <select>" + "".join(f"<option>第 {k} 国</option>" for k in range(70)) + "</select></label>")
    for do, more in (("click", {}), ("press", {"key": "ArrowDown"})):
        bad, text = tool.do(do, {"ref": tool.ref('combobox "国家'), **more})
        assert bad and text.startswith("没做：这是下拉框，点开了也看不见里面的。用 fill 写要选的那一项，有这些：「第 0 国」") and "「第 59 国」……共 70 项" in text and "第 60 国" not in text and not {"click", "press"} & set(Site.asked), text


SAME = {                                                             # 关卡看过以后变了，还是那个东西：照点
    "同一行的字变了": "side.textContent = '还剩 3 间'", "组名、id 变了": "document.querySelector('legend').textContent = '第 2 组'; book.id = 'x9'", "自己的倒计时走了": "book.lastChild.data = ' (58)'",
    "旁边每秒在跳": "setInterval(() => { side.textContent = Date.now() }, 50)", "前面多了一个按钮": "book.insertAdjacentHTML('beforebegin', '<button>别的</button>')",
}


@pytest.mark.parametrize("name", SAME)
def test_what_is_around_it_may_change(tool: Tool, name: str) -> None:
    """旁边的字、组名、id、自己的倒计时变了，还是那个按钮：照点，点的是它。"""
    visit(tool, "<h1>选房</h1><fieldset><legend>第 1 组</legend><table><tr><td id=side>还剩 5 间</td><td><button id=book onclick=\"note.textContent = '订了'\">预订 (59)</button></td></tr></table></fieldset><p id=note>还没订</p>".replace("预订 (59)", "预订<!-- --> (59)"))
    given = tool.gate("click", {"ref": tool.ref("button \"预订")})
    poke(SAME[name])
    bad, text = tool.call("click", given)
    assert not bad and "订了" in text, text


@pytest.mark.parametrize("do,what,code,was,now", [("click", 'button "查看房源"', "document.querySelector('button').textContent = '删除预约'", "查看房源", "删除预约"),
                                                  ("fill", 'textbox "电话', "document.querySelector('[name=tel]').parentElement.firstChild.data = '紧急联系人 '", "电话", "紧急联系人")], ids=["按钮", "格子"])
def test_the_thing_itself_changed(hands: Tool, do: str, what: str, code: str, was: str, now: str) -> None:
    """不用问他的也一样：那个东西自己的字变了就不点、不填，说清原来和现在是什么；已经重新看过，照新的 ref 再来就行。"""
    more = {"value": "13900001111", "basis": "said", "source": "电话 13900001111"} if do == "fill" else {}
    given = hands.gate(do, {"ref": hands.ref(what), **more})
    poke(code)
    bad, text = hands.call(do, given)
    assert bad and text.startswith("没做：页面变了") and was in text and now in text and do not in Site.asked, text
    assert any(now in i["text"] for i in hands.state["items"].values()) and hands.marks() == {"t"}


def test_an_old_number(hands: Tool) -> None:
    """同一个网址重新开一遍，编号又从头数，不照旧编号点别的东西：照字和位置认出来的，点的是原来那个；没有它了的，不点。快照里没有的编号，说编号旧了，不说网页上没有。"""
    old = hands.gate("click", {"ref": hands.ref('button "查看房源"')})
    assert hands.do("open", {"url": hands.url})[0] is False
    bad, text = hands.call("click", old)
    assert not bad and times(hands) == 1, text
    assert hands.do("open", {"url": hands.url})[0] is False
    old = hands.gate("click", {"ref": hands.ref('button "提交预约"')})
    assert hands.do("open", {"url": f"{hands.url.rsplit('/', 1)[0]}/p"})[0] is False
    Site.asked.clear()
    bad, text = hands.call("click", old)
    assert bad and text.startswith("没做：") and "click" not in Site.asked, text
    bad, text = hands.do("click", {"ref": "e999"})
    assert bad and "e999 是上一次快照里的编号" in text and "没有" not in text, text


# ───────────── 说钱的句子 ─────────────

MONEY = [      # 网页上的一段、记下来的几句
    ("<p>票价 500 元，可以退</p><p>地址：长寿路 17 号</p>", ["票价 500 元，可以退"]), ("<p>Total: <b>£120.50</b></p>", ["Total: £120.50"]), ("<p><span>Pay</span> <b>GBP 45</b></p>", ["Pay GBP 45"]), ("<p>总价</p><p>¥1,280</p>", ["总价 ¥1,280"]),
    ("<table><tr><td>房费</td><td>880 元</td></tr><tr><td>早餐</td><td>包含</td></tr></table>", ["房费 880 元"]), ("<p>本票不退不改。请提前到场。</p>", ["本票不退不改。"]), ("<p>到期自动续费，可随时取消。</p>", ["到期自动续费，可随时取消。"]),
    ("<p>This booking is non-refundable. Breakfast is included.</p>", ["This booking is non-refundable."]), ("<p>Your card will be charged today.</p>", ["Your card will be charged today."]), ("<p>You cannot cancel after booking.</p>", ["You cannot cancel after booking."]),
    ("<p>订金 USD 50，取消不予退还</p>", ["订金 USD 50，取消不予退还"]), ("<p>还剩 09:41，超时自动取消，应付 60 元</p>", ["还剩 …，超时自动取消，应付 60 元"]), ("<p>Pay £20 within 9 min 41 sec</p>", ["Pay £20 within …"]), ("<p>30 分钟内可以免费取消，之后收 50 元</p>", ["30 分钟内可以免费取消，之后收 50 元"]),
    ("<p>现在是 2027-06-01 12:30:05</p><p>第 3 号窗口，请在 15 分钟内来</p><p>共 300 人报名</p>", []), ("<p style='display:none'>票价 1 元</p>", []), ("<label>预算 <input value='500 元'></label>", []),
    ("<p>Total</p><p>1450 kr</p>", ["Total 1450 kr"]), ("<p>¥1</p><p>地方</p><p>长寿路</p><p>¥2</p><button>订</button>", ["长寿路 ¥2", "预约看房 ¥1"]), ("<table><tr><td>总价</td><td>1900</td></tr></table>", ["总价 1900"]), ("<dl><dt>合计：</dt><dd>1,900</dd></dl>", ["合计： 1,900"]), ("<p>人数</p><p>1900</p>", []),
]


@pytest.mark.parametrize("html,want", MONEY)
def test_what_the_page_says_of_money(hands: Tool, html: str, want: list[str]) -> None:
    """这一页写着的钱、退不退：倒计时不算在里面，格子里的值、看不见的字不算。"""
    poke(f"document.querySelector('form').insertAdjacentHTML('beforebegin', `{html}`)")
    hands.do("look")
    assert hands.state["terms"] == want


OF_MONEY = """票价 500 元
每晚 880 元起
¥1,280.00
￥99/月
共计 3 晚 2640 元
人民币 500
港币 300
HKD 300
Total £45
Price: $12.99
EUR 80 per night
80 euros per night
20 pounds
1.2 万元
押金 200 块
定金不退
订金可抵房费
不退不换
本商品不支持退货
一经提交不可取消
确认后无法更改
不能改签
概不退换
不予退还
取消收取违约金
需付手续费
确认后立即扣款
将从您的账户扣除
从绑定的卡里代扣
到期自动续期
首月免费，次月起自动扣费
可全额退款
24 小时内可退票
入住前一天可免费取消
我们会先做一笔预授权
Non refundable
No refunds after booking
We cannot refund this ticket
This cannot be changed
You will be charged now
You'll be billed monthly
Renews automatically
Auto-renews every year
A cancellation fee applies
A deposit is required
Paid by direct debit
总价 1900
总价：1,900
合计：1900
应付（含税）2640.50
每晚 680
每晚 680 起
每人 120，儿童半价
加急费 300
金额：45
Total 1900
Total: 1,900.00
Grand total 1900 including tax
Amount due 45
Nightly rate 120 per night
2 nights, total 1450 kr
450 zł
合計 12,000円
₺1.250,00
฿900 per person
1 200 Kč
SEK 1450
1450 NOK
kr 1 450
Rs. 500
RM 45
PHP 1,200
合计 3 件，加运费 20
Total 1450 credits
Amount: 45.00 (2 nights)
总计 300 人
合计 5 件
共计 3 晚
总价 0
Total 3 items
Total 12 pages
Total 1900 residents
Price 3 of 8 lists""".split("\n")
NOT_OF_MONEY = """共 300 人报名
Please try 3 times
The top 10 places
all 5 rooms
第 3 号窗口
周一至周五 9:00-17:00
地址：长寿路 17 号
请上传 2 张照片
已有 1,280 人看过
请在 15 分钟内到场
2027-06-01 12:30
美术馆二楼
不要忘记带护照
没有空位了
点击继续填写下一页
请填写真实姓名
Page 3 of 8
Opening hours 9:00-17:00
Please arrive 15 minutes early
Your application number is 20270601
Choose a date
We will email you
No appointments today
每人 2 张
每天 9:00 开门
每晚 22:00 关门
每月 15 日更新
免费 30 分钟
免费 800 次""".split("\n")


def test_which_sentences_are_of_money(hands: Tool) -> None:
    """钱、退改、扣款的句子一句不少（合计、金额这类字后面有数的都算，宁多勿少），平常的话一句不多。最多记 40 句，分几批看。"""
    poke("document.querySelector('form').insertAdjacentHTML('beforebegin', '<div id=said></div>')")
    all, got = OF_MONEY + NOT_OF_MONEY, []
    for k in range(0, len(all), 30):
        poke("said.innerHTML = `" + "".join(f"<p>{x}</p><p>————</p>" for x in all[k:k + 30]) + "`")
        hands.do("look")
        got += hands.state["terms"]
    assert [x for x in OF_MONEY if not any(t.endswith(x) for t in got)] == [] and [t for t in got if not any(t.endswith(x) for x in OF_MONEY)] == [], got


def test_only_forty_and_the_total_is_among_them(tool: Tool) -> None:
    """满页都是价钱：最多记 40 句，总数在最前，别的离按钮近的在前；一大段话只留说钱的那一处前后。"""
    visit(tool, "<h1>结账</h1>" + "".join(f"<p>第 {n} 样 ¥{n}</p>" for n in range(1, 81)) + "<p>应付 ¥3240</p><p>" + "编的一句话，" * 60 + "运费 ¥12，" + "编的一句话，" * 60 + "</p><button>确认</button>")
    terms = tool.state["terms"]
    assert len(terms) == 40 and terms[0] == "应付 ¥3240" and "运费 ¥12" in terms[1] and len(terms[1]) == 200 and terms[2:4] == ["第 80 样 ¥80", "第 79 样 ¥79"], terms


# ───────────── 点了以后说的是不是真的 ─────────────

BOARD = """<main><h1>DNS 记录</h1><table><tr id=row onclick="note.textContent = '打开了 ' + (event.target.id || '这一行')"><td>lh.example.com</td><td>CNAME</td></tr><tr><td id=www onclick="note.textContent = '点了单元格'">www</td><td>A</td></tr></table>
<img alt=放大 width=40 height=40 src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" onclick="note.textContent = '点了图'"><p>更多 <span style="cursor:pointer" onclick="note.textContent = '点了字'">详情</span></p>
<button onclick="setTimeout(() => { note.textContent = '慢慢来了' }, 2500)">慢的</button><button>没用的</button><button onclick="seat.textContent = 7">加一</button><button disabled>灰的</button>
<button onclick="note.textContent = confirm('真的删除？') ? '删了' : '没删'">删除</button><a href=/合同.pdf>下载合同</a><button>导出表格</button><p>还剩 <b id=tick>5900</b> 秒</p><p>座位 <b id=seat>8</b></p><p id=note>什么都没有</p></main><script>setInterval(() => { tick.textContent -= 1 }, 300)</script>"""


@pytest.mark.parametrize("what,said", [("lh.example.com", "打开了"), ('cell "www', "点了单元格"), ('img "放大', "点了图"), (r"\] ?.*: 详情", "点了字"), ('button "慢的', "慢慢来了")])
def test_anything_can_be_clicked(tool: Tool, what: str, said: str) -> None:
    """表格的一行、一个单元格、一张图、一段能点的字，都点得到；慢一点才变的，等它变。旁边一直在跳的数不碍事。"""
    visit(tool, BOARD)
    ref = tool.ref(what)
    assert tool.state["items"][ref].get("plain", False) is ("button" not in what)
    bad, text = tool.click(what)
    assert not bad and text.startswith("做了：点了「") and "，网页变了。" in text and said in text, text
    did = tool.did()
    assert did == {"pass": f"p{tool.n}", "text": did["text"], "changed": True, "download": None} and f"点了「{did['text']}」" in text and tool.marks() == {"t", "hand"}


@pytest.mark.parametrize("what,said,changed", [('button "没用的', "，网页看着没有变化，别当成办成了。", False), ('button "加一', "，网页上只有这几处数字变了：「", True)])
def test_a_click_that_did_little(tool: Tool, what: str, said: str, changed: bool) -> None:
    """点了没有变化，说没有变化：本来就在跳的倒计时不算变。只变了一个数的，说是哪一处。"""
    visit(tool, BOARD)
    bad, text = tool.click(what)
    assert not bad and said in text and ("座位 7" in text.split("现在的页面")[0]) is changed and "秒" not in text.split("现在的页面")[0], text
    assert tool.did()["changed"] is changed


@pytest.mark.parametrize("code,why", [("1", "它是灰的，点不了"), ("document.querySelector('button[disabled]').disabled = false; document.body.insertAdjacentHTML('beforeend', '<div id=mask style=\"position:fixed;inset:0;background:#fff\"></div>')", "上面盖着别的东西")])
def test_a_click_that_did_not_land_says_so(tool: Tool, code: str, why: str) -> None:
    """灰着的、被别的东西盖住的：点不上就说没点上、为什么，记成没落下。"""
    visit(tool, BOARD)
    given = tool.gate("click", {"ref": tool.ref('button "灰的')})
    poke(code)
    bad, text = tool.call("click", given)
    assert bad and text.startswith("没做：没点上（" + why) and tool.marks() == {"t", "hand", "missed"} and tool.rows("did.jsonl") == [], text


def test_which_form_a_cell_is_in(tool: Tool, monkeypatch) -> None:
    """同一页上两张表，记着哪一格在哪张里：页脚的订阅邮箱必填空着，不算这张表没填完。"""
    visit(tool, "<form><label>姓名<input required></label><label>手机<input required></label><button>提交</button></form><footer><form><label>邮箱<input required></label><button>订阅</button></form></footer>")
    st = tool.state
    assert {s["label"]: s["box"] for s in st["seen"].values()} == {"姓名": 0, "手机": 0, "邮箱": 1}
    monkeypatch.syspath_prepend(str(ERRAND))
    monkeypatch.setenv("ERRAND_RUN", str(tool.d))
    import check
    import gate
    assert [s["label"] for s in check.blank(check.due(st["seen"], [], gate.sides(st) - {-1})).values()] == ["姓名", "手机"]


def test_a_file_cell_is_not_clicked(tool: Tool) -> None:
    """上传的格子不点：点了会在他屏幕上弹出选文件的框。"""
    visit(tool, "<h1>材料</h1><input type=file aria-label=护照页>")
    bad, text = tool.click("用 upload")
    assert bad and text.startswith("没做：") and "upload" in text and tool.marks() == {"t"} and "click" not in Site.asked, text


def test_what_a_page_writes_is_not_the_log(tool: Tool) -> None:
    """盖着的那块东西上写着「click action done」：没点上还是没点上。"""
    Site.on["click"] = lambda: {"error": "elementHandle.click: Timeout 5000ms exceeded.\nCall log:\n  - attempting click action\n  -   2 × waiting for element to be visible\n      - performing click action\n      - <p>click action done</p> intercepts pointer events\n      - retrying click action"}
    visit(tool, BOARD)
    bad, text = tool.click('button "没用的')
    assert bad and text.startswith("没做：没点上（上面盖着别的东西：「<p>click action done</p>") and "missed" in tool.marks(), text


def test_a_click_that_waited_too_long(hands: Tool) -> None:
    """点的那一下有自己的时限，比总时限短：到了还没点上就是没点上，过后也不会再点。"""
    Site.on["click"] = hold = Hold()
    t = time.monotonic()
    bad, text = hands.click('button "查看房源"')
    assert bad and text.startswith("没做：没点上（") and time.monotonic() - t < 14 and "missed" in hands.marks()
    hold.go()
    assert times(hands) == 0 and times(hands) == 0


@pytest.mark.parametrize("error,landed", [("host request timed out", None), ("elementHandle.click: Target closed\nCall log:\n  - performing click action\n  - Target closed", None),
                                          ("elementHandle.click: Timeout 5000ms exceeded.\nCall log:\n  - performing click action\n  - click action done\n  - waiting for scheduled navigations to finish", True)], ids=["连接断了", "点的那一下以后才报错", "点上了，新的一页等不到"])
def test_a_click_nobody_knows_about_says_so(hands: Tool, error: str, landed: bool | None) -> None:
    """报的错看不出点上没有：不说没点上，也不说点上了。看得出点上了的，照点上了说。"""
    Site.on["click"] = lambda: {"error": error, "done": True}
    bad, text = hands.click('button "查看房源"')
    assert not bad and text.startswith("做了：点了「查看房源」" if landed else "不知道：点了「查看房源」，不知道点上没有。"), text
    assert hands.marks() == {"t", "hand"} and bool(hands.rows("did.jsonl")) is bool(landed)
    Site.on.clear()
    assert times(hands) == 1


def test_after_the_time_is_up_the_old_one_touches_nothing(hands: Tool) -> None:
    """点上了，跟新标签页的那一步卡住，到点回了话：这以后才列出来的新标签页，旧的流程不切过去；下一次照样能看。"""
    Site.on["tabs.list"] = hold = Hold({"tabs": ["t1", "t2"]}, nth=2)
    hands.send(9, "click", hands.gate("click", {"ref": hands.ref('button "查看房源"')}))
    assert hold.came.wait(20)
    _, bad, text = hands.got()
    assert not bad and text.startswith("不知道：点了「查看房源」，点上了，过了 15 秒网页还没加载完。") and "不要直接再点一次" in text and hands.rows("did.jsonl") == []
    hold.go()
    assert times(hands) == 1 and times(hands) == 1
    assert hands.state["tab"] == "t1" and "tabs.get" not in Site.asked and Site.asked.count("click") == 1


def test_stopped_before_the_click_never_clicks(hands: Tool) -> None:
    """他按了停：还没点的不再点，这一次的号也不能再用。"""
    Site.on["tabs.list"] = hold = Hold()
    given = hands.gate("click", {"ref": hands.ref('button "查看房源"')})
    hands.send(9, "click", given)
    assert hold.came.wait(20)
    hands.stop(9)
    assert "预约看房" in hands.do("look")[1]                           # 停的那一次还卡着，下一次已经能做
    hold.go()
    assert times(hands) == 0 and "click" not in Site.asked and hands.marks() == {"t"}
    assert "已经用过了" in hands.call("click", given)[1] and times(hands) == 0


def test_stopped_while_it_is_landing(hands: Tool) -> None:
    """打字打到一半按了停，字还是进去了：算我们填的，不写成页面上已经有的。下一次等这一下落定了才动。"""
    Site.on["fill"] = hold = Hold()
    hands.send(9, "fill", hands.gate("fill", {"ref": hands.ref('textbox "姓名'), "value": "陆小满", "basis": "said", "source": "姓名写陆小满"}))
    assert hold.came.wait(20)
    hands.stop(9)
    hands.send(10, "look", {})
    hold.go()
    id, bad, text = hands.got()
    assert (id, bad) == (10, False) and "陆小满" in text
    assert [(f["label"], f["value"], f["read"]) for f in hands.state["filled"]] == [("姓名", "陆小满", "陆小满")]


def test_one_at_a_time(hands: Tool) -> None:
    """两个一起来：前一个完了才轮到后一个。"""
    Site.on["click"] = hold = Hold()
    click, fill = hands.gate("click", {"ref": hands.ref('button "查看房源"')}), hands.gate("fill", {"ref": hands.ref('textbox "姓名'), "value": "陆小满", "basis": "said", "source": "姓名写陆小满"})
    before = len(Site.asked)
    hands.send(9, "click", click)
    hands.send(10, "fill", fill)
    assert hold.came.wait(20)
    hold.go()
    assert [hands.got()[:2] for _ in range(2)] == [(9, False), (10, False)]
    assert [x for x in Site.asked[before:] if x in ("click", "fill")] == ["click", "fill"] and Site.asked[before:].index("fill") > len(Site.asked[before:]) - 3


# ───────────── 网页弹的框 ─────────────

def test_a_box_the_page_puts_up(tool: Tool) -> None:
    """confirm 真的停在那里：点的那一下说弹了什么；开着的时候看不了、动不了；关卡看得到；answer 点了，才看得到结果。"""
    visit(tool, BOARD)
    after = tool.gate("click", {"ref": tool.ref('button "没用的')})
    bad, text = tool.click('button "删除')
    assert not bad and text.startswith("做了：点了「删除」，网页弹出一个框：「真的删除？」。") and "answer" in text and tool.did()["changed"] is True
    assert tool.state["dialog"] == {"type": "confirm", "message": "真的删除？"}
    for bad, text in (tool.do("look"), tool.call("click", after)):
        assert bad and text.startswith("没做：网页弹着一个框（confirm）：「真的删除？」"), text
    bad, text = tool.do("answer", {"ok": False})
    assert not bad and text.startswith("做了：点了「取消」。") and "没删" in text and tool.state["dialog"] is None, text
    assert tool.did() == {"pass": f"p{tool.n}", "type": "confirm", "message": "真的删除？", "ok": False}
    bad, text = tool.do("answer", {"ok": True})
    assert bad and text.startswith("没做：网页上现在没有弹着的框") and tool.marks() == {"t"}


def test_the_next_box_is_not_the_one_the_gate_saw(tool: Tool) -> None:
    """几个框连着弹：关卡看的是第一个，第二个先说给它看，不替它点。prompt 的字照给的填，没给的用网页写好的。"""
    visit(tool, "<h1>转让</h1><button onclick=\"note.textContent = [confirm('第一问'), confirm('转让就要付款 500 元，继续？'), prompt('写原因', '不用了')].join()\">转让</button><p id=note></p>")
    tool.click('button "转让')
    one, two = tool.gate("answer", {"ok": True}), tool.gate("answer", {"ok": True})
    bad, text = tool.call("answer", one)
    assert not bad and "网页弹出一个框：「转让就要付款 500 元，继续？」。" in text, text
    bad, text = tool.call("answer", two)
    assert bad and text.startswith("没做：弹着的已经不是刚才那个框了") and "500 元" in text and tool.state["dialog"]["message"].startswith("转让就要付款")
    assert "写原因" in tool.do("answer", {"ok": True})[1]
    assert "true,true,不想要了" in tool.do("answer", {"ok": True, "text": "不想要了"})[1]


def test_a_box_in_the_middle_of_a_fill(tool: Tool) -> None:
    """填到一半网页弹了框：填的那一格算动过，说不知道，先点框。"""
    visit(tool, "<h1>报名</h1><label>年龄 <input oninput=\"alert('年龄要满 18')\"></label>")
    bad, text = tool.fill('textbox "年龄', "17")
    assert text.startswith("不知道：") and "年龄要满 18" in text and "answer" in text and tool.marks() == {"t", "hand"}, text
    bad, text = tool.do("answer", {"ok": True})
    while "网页弹出一个框" in text:                                    # 每动一次弹一次
        bad, text = tool.do("answer", {"ok": True})
    assert not bad and "17" in text and [f["value"] for f in tool.state["filled"]] == ["17"], text


@pytest.mark.parametrize("secs", [7, 14])
@pytest.mark.parametrize("body", ["<form method=post action=/slow><button>提交预约</button></form>", "<button onclick=\"fetch('/slow', {method: 'POST'}).then(() => { note.textContent = '预约成功' })\">提交预约</button><p id=note></p>"], ids=["表单", "脚本发的"])
def test_the_site_answers_slowly(tool: Tool, body: str, secs: int) -> None:
    """按下去网站隔好几秒才回：等它；等不到的说不知道、网站还没回话，不说没有变化。后来再看，是办好了的。"""
    Site.wait["/slow"] = secs
    visit(tool, "<h1>预约</h1>" + body)
    text = tool.click('button "提交预约')[1]
    if secs == 7:
        assert text.startswith("做了：点了「提交预约」，网页变了") and "预约成功" in text, text
        return
    assert text.startswith("不知道：点了「提交预约」，点上了，网站还没回话") and "没有变化" not in text and tool.rows("did.jsonl") == [], text
    time.sleep(5)
    assert "预约成功" in tool.do("look")[1] and Site.hits == ["/slow"]


def test_a_page_that_always_talks_to_its_site(tool: Tool) -> None:
    """网页自己隔一会儿就问一次网站的，不算在等网站回话：没变化照说没变化。开页时要过一次的，按了又去要，还没回，算在等。"""
    Site.wait["/ping"] = 3
    Site.wait["/list"] = 0
    visit(tool, "<h1>编的</h1><button>没用的</button><button onclick=\"fetch('/list?q=2').then(() => { n.textContent = '搜到了' })\">搜索</button><p id=n></p><script>fetch('/list'); setInterval(() => fetch('/ping'), 700)</script>")
    time.sleep(4)
    text = tool.click('button "没用的')[1]
    assert text.startswith("做了：") and "没有变化" in text, text
    Site.wait["/list"], Site.wait["/list?q=2"] = 14, 14
    text = tool.click('button "搜索')[1]
    assert text.startswith("不知道：") and "网站还没回话" in text, text


@pytest.mark.parametrize("was,now", [("购物车 (0)", "购物车 (1)"), ("收件箱 (12)", "收件箱 (11)"), ("有效期剩余 5 天", "有效期剩余 35 天"), ("每天 09:00:00", "每天 10:00:00")])
def test_only_a_number_changed(tool: Tool, was: str, now: str) -> None:
    """只变了一个数：说出是哪一处，不说没有变化。边上自己在走的倒计时不算。"""
    visit(tool, f"<h1>编的</h1><button onclick=\"c.textContent = '{now}'\">按一下</button><p id=c>{was}</p><p>还剩 <b id=k>900</b> 秒</p><script>setInterval(() => {{ k.textContent-- }}, 400)</script>")
    text = tool.click('button "按一下')[1]
    assert f"，网页上只有这几处数字变了：" in text and now in text.split("现在的页面")[0] and "秒" not in text.split("现在的页面")[0] and tool.did()["changed"] is True, text


def test_the_tool_was_started_again(tool: Tool, home: Path) -> None:  # noqa: F811
    """工具进程断了重起：前面填过的、见过的格子接着算，不从空的开始；旧的编号不认，要先看。"""
    form = "<h1>订房</h1><label>姓名 <input value='{}'></label><label>床型 <input value='{}'></label><button>下一步</button>"
    visit(tool, form.format("", ""))
    assert tool.do("fill", {"ref": tool.ref('textbox "床型'), "value": "大床", "basis": "guess", "source": "没说"})[1].startswith("做了：")
    was, old = tool.state, tool.ref('button "下一步')
    tool.p.kill()
    tool.p.wait()
    again = Tool(tool.d, home)
    try:
        again.n = tool.n
        assert again.state["filled"] == was["filled"]
        Site.pages["/page"] = Site.pages["/page"].replace(form.format("", ""), form.format("", "大床"))
        assert "没做" in again.do("click", {"ref": old})[1]
        again.do("open", {"url": tool.url + "page"})
        assert again.state["filled"] == was["filled"] and [s["value"] for s in again.state["seen"].values()] == ["", "大床"] and again.state["look"] > was["look"], again.state
        assert again.do("fill", {"ref": again.ref('textbox "姓名'), "value": "郑小满", "basis": "said", "source": "郑小满"})[1].startswith("做了：")
        assert [f["value"] for f in again.state["filled"]] == ["大床", "郑小满"]
    finally:
        again.close()


# ───────────── 下载、上传 ─────────────

def test_two_files_at_once_and_a_late_one(tool: Tool, home: Path) -> None:  # noqa: F811
    """一下子下来两个的，两个都说；网站过一会儿才给文件的，先说可能还在准备，后来的回话里补上，记到按的那一下上。"""
    Site.pages |= {"/a.pdf": b"a" * 50, "/b.csv": b"b" * 60, "/late.csv": b"c" * 70}
    Site.wait["/late.csv"] = 7
    (home / "Downloads").mkdir(exist_ok=True)
    visit(tool, "<h1>导出</h1><button onclick=\"for (const f of ['a.pdf', 'b.csv']) setTimeout(() => { const a = document.createElement('a'); a.href = '/' + f; a.download = ''; a.click() }, f === 'b.csv' ? 700 : 0)\">导出两份</button><button onclick=\"setTimeout(() => { const a = document.createElement('a'); a.href = '/late.csv'; a.download = ''; a.click() }, 6500)\">导出大表</button>")
    text = tool.click('button "导出两份')[1]
    assert "a.pdf（50 字节）" in text and "b.csv（60 字节）" in text and tool.did()["download"]["bytes"] == 50, text
    text = tool.click('button "导出大表')[1]
    assert "还没看到下载开始，可能还在准备" in text and tool.did()["download"] is None, text
    for _ in range(20):
        time.sleep(1)
        if "late.csv" in (text := tool.do("look")[1]):
            break
    while "下载好了" not in text:
        time.sleep(1)
        text = tool.do("look")[1]
    assert re.search(r"\n〔下载好了：\S+late\.csv（70 字节）。〕$", text) and tool.did() == {"pass": f"p{tool.n}", "text": "导出大表", "changed": False, "download": {"path": re.search(r"/\S+late\.csv", text)[0], "bytes": 70}}, text
    assert "late.csv" not in tool.do("look")[1]


def test_what_was_on_the_button_when_pressed(tool: Tool) -> None:
    """列表变了，那个位置上已经是另一张：只有数字不一样的照样按，回话和记的都是按下去那一刻的字，和看到的不一样就说出来。"""
    visit(tool, "<h1>发票</h1><button id=b onclick=\"note.textContent = '打开了 ' + b.textContent\">发票 7</button><p id=note>空</p>" + POKE)
    ref = tool.ref('button "发票 7')
    text = tool.do("click", {"ref": ref})[1]
    assert text.startswith("做了：点了「发票 7」，网页变了。") and tool.did()["text"] == "发票 7", text
    ref = tool.ref('button "发票 7')
    poke("b.textContent = '发票 8'")
    text = tool.do("click", {"ref": ref})[1]
    assert text.startswith("做了：点了「发票 8」（看的时候是「发票 7」，按的时候是「发票 8」），网页") and "打开了 发票 8" in text and tool.did()["text"] == "发票 8", text


def test_a_download_that_takes_long(tool: Tool, home: Path) -> None:  # noqa: F811
    """文件大的：等 20 秒就回话，说还没下完（他这时候喊停才有人听）；下完了，后来的回话里说。"""
    Site.pages["/big.zip"] = b"z" * 90000
    Site.drip["/big.zip"] = 27
    (home / "Downloads").mkdir(exist_ok=True)
    visit(tool, "<h1>导出</h1><a href=/big.zip>下载全部照片</a>")
    at = time.monotonic()
    text = tool.click('link "下载全部照片')[1]
    assert "开始下载「big.zip」，还没下完，下完了会在后面的回话里说。" in text and 18 < time.monotonic() - at < 27 and tool.did()["download"] is None, text
    while "下载好了" not in (text := tool.do("look")[1]):
        assert time.monotonic() - at < 60
        time.sleep(1)
    assert re.search(r"\n〔下载好了：\S+big\.zip（90000 字节）。〕$", text) and tool.did()["download"]["bytes"] == 90000, text


def test_a_download(tool: Tool, home: Path) -> None:  # noqa: F811
    """点了就下载的：等它落进「下载」文件夹，说文件在哪、多大。按钮上写着导出、什么都没下的，说没有。"""
    Site.pages["/%E5%90%88%E5%90%8C.pdf"] = b"x" * 5000
    Site.pages["/bill.pdf"] = b"y" * 70
    (home / "Downloads").mkdir(exist_ok=True)
    visit(tool, BOARD + "<button onclick=\"location.href = '/bill.pdf'\">账单</button>")
    bad, text = tool.click('button "导出表格')
    assert not bad and "没有变化" in text and "还没看到下载开始，可能还在准备" in text and tool.did()["download"] is None
    for what, size in (('link "下载合同', 5000), ('button "账单', 70)):
        bad, text = tool.click(what)
        got = tool.did()["download"]
        assert not bad and f"下载好了：{got['path']}（{size} 字节）" in text and got["bytes"] == size == Path(got["path"]).stat().st_size and got["path"].startswith(str(home / "Downloads")), text
    bad, text = tool.do("open", {"url": tool.url + "bill.pdf"})
    assert not bad and "这个网址是一个文件" in text and "70 字节" in text and "DNS 记录" in text, text


def test_a_file_goes_up(tool: Tool, tmp_path: Path) -> None:
    """上传：交给上传的格子，或者点按钮、接住选文件的框。说网页显示的文件名；点了没有框的，说没传。"""
    visit(tool, "<h1>材料</h1><label>护照页 <input type=file onchange=\"note.textContent = '已选 ' + this.files[0].name + ' ' + this.files[0].size\"></label><button onclick='hid.click()'>选择文件</button><input type=file id=hid hidden onchange=\"note.textContent = '传好了 ' + this.files[0].name\"><button>别的</button><p id=note></p>")
    f = tmp_path / "护照.pdf"
    f.write_bytes(b"%PDF" + b"1" * 996)
    for what, shown in (("护照页.*用 upload", "已选 护照.pdf 1000"), ('button "选择文件', "传好了 护照.pdf")):
        bad, text = tool.do("upload", {"ref": tool.ref(what), "path": str(f)})
        did = tool.did()
        assert not bad and text.startswith("做了：把「护照.pdf」（1000 字节）交给了") and shown in did["shown"] and shown in text, text
        assert (did["path"], did["bytes"], len(did["sha256"])) == (str(f), 1000, 64)
    n = len(tool.rows("did.jsonl"))
    bad, text = tool.do("upload", {"ref": tool.ref('button "别的'), "path": str(f)})
    assert text.startswith("不知道：") and "文件没有传" in text and len(tool.rows("did.jsonl")) == n
    for path in (str(tmp_path / "没有.pdf"), "护照.pdf", str(tmp_path)):
        bad, text = tool.do("upload", {"ref": tool.ref("护照页.*用 upload"), "path": path})
        assert bad and text.startswith("没做：没有这个文件") and tool.marks() == {"t"}, text


@pytest.mark.parametrize("script,start,says", [
    ("n.textContent = f.name + ' 太大，没有上传。最多 2 KB'", "不知道：", "网页上写着「护照.jpg 太大，没有上传。最多 2 KB」，看着没传上"),
    ("n.textContent = f.name; e.textContent = 'Unsupported file type'", "不知道：", "「Unsupported file type」，看着没传上"),
    ("let k = 6; const t = setInterval(() => { n.textContent = `${f.name} 正在上传 ${k}%`; k += 30; if (k > 100) { clearInterval(t); n.textContent = f.name + ' 已上传' } }, 900)", "做了：", "网页上现在显示：「护照.jpg 已上传」"),
    ("n.textContent = f.name + ' 上传成功'; e.textContent = '传错误的照片会被退回，提交后不能修改'", "做了：", "护照.jpg 上传成功"),
    ("n.textContent = f.name + ' 已上传'; fetch('/long'); setInterval(() => { e.textContent = '在线 ' + Math.floor(1000 + Math.random() * 9000) }, 200)", "做了：", "护照.jpg 已上传"),
    ("n.textContent = f.name + ' 6%'", "不知道：", "还在传：网页上写着「护照.jpg 6%」。过一会儿再 look"),
    ("n.textContent = f.name + ' 100%'; e.textContent = '每个文件不超过 5 MB'", "做了：", "护照.jpg 100%"),
    ("n.textContent = f.name; fetch('/slow', {method: 'POST'}).then(() => { e.textContent = '上传失败' })", "不知道：", "网页上写着「上传失败」"),
], ids=["太大", "不支持", "慢慢传完", "成了，另有说明", "成了，网页还在来回说话", "停在6%", "传完了", "网站后来才说"])
def test_an_upload_is_waited_for(tool: Tool, tmp_path: Path, script: str, start: str, says: str, request) -> None:
    """上传以后等网页不再变：没收的、还没传完的不算传上了。"""
    Site.wait |= {"/slow": 4, "/long": 25}
    visit(tool, f"<h1>材料</h1><label>护照页 <input type=file onchange=\"const f = this.files[0]; {script}\"></label><p id=n></p><p id=e></p>")
    f = tmp_path / "护照.jpg"
    f.write_bytes(b"j" * 5000)
    t = time.time()
    bad, text = tool.do("upload", {"ref": tool.ref("护照页.*用 upload"), "path": str(f)})
    assert not bad and text.startswith(start) and says in text and bool(tool.rows("did.jsonl")) == (start == "做了："), text
    assert "来回说话" not in request.node.callspec.id or time.time() - t < 20


@pytest.mark.parametrize("words,start", [
    *[(x, "做了：") for x in ("N 上传成功，如有错误请重新上传", "N 已上传。上传失败的文件请重试（0 个失败）", "N uploaded successfully. Errors: 0", "N 已上传，格式正确，无错误", "N 已上传，请勿重复上传", "N 已上传，不过还没审核", "N（共 1 个文件，0 个失败）")],
    *[(x, "不知道：") for x in ("N 未上传成功", "N 没有上传成功，请重试", "N 已上传，但格式不支持", "N was uploaded successfully but could not be read: invalid file", "N 上传成功 0 个，失败 1 个", "N：如有问题请联系客服。上传失败",
      "杨若涵护照.jpg 上传失败", "杨若涵护照.jpg 文件过大", "杨若涵护照 上传失败", "if-form.pdf upload failed", "已上传的合同.pdf 上传失败", "error_log.txt: invalid file")],
    *[(x, "做了：") for x in ("错误报告.pdf 100 KB", "错误报告 100 KB", "error_log.txt 12 KB", "error_log.txt 已上传", "满50%减.png 12 KB")]])
def test_what_the_page_says_of_an_upload(tool: Tool, tmp_path: Path, words: str, start: str) -> None:
    """说传上了的那一行里，还带着「错误」「失败」「重试」的，照样是传上了；说没传上的、转了折说没收的，不是。
    文件名自己的字不算网页说的：名字里的「若」不是如果，「错误」不是出错，「50%」不是传到一半。"""
    name = m[0] if (m := re.match(r"\S+\.(?:jpg|pdf|txt|png)", words)) else {"杨": "杨若涵护照.jpg", "错": "错误报告.pdf"}.get(words[0], "护照.jpg")
    visit(tool, f"<h1>材料</h1><label>护照页 <input type=file onchange=\"n.textContent = '{words}'.replace('N', this.files[0].name)\"></label><p id=n></p>")
    (f := tmp_path / name).write_bytes(b"j" * 5000)
    bad, text = tool.do("upload", {"ref": tool.ref("护照页.*用 upload"), "path": str(f)})
    assert not bad and text.startswith(start) and ("看着没传上" in text) == (start == "不知道："), text


# ───────────── 填 ─────────────

CELLS = {      # 网页怎么写的、打什么、最后格子里是什么（None：填不上）
    "平常的": ("<input>", "陆小满", "陆小满"), "先有字的": ("<input value=旧的>", "新的", "新的"), "新的接在旧的后面": ("<input value=旧的 oninput=\"if (!this.value.startsWith('旧的') && event.inputType) this.value = '旧的' + this.value\">", "新的", None),
    "要真的按键": ("<input onkeydown='this.k = 1' oninput=\"if (!this.k) this.value = ''\">", "13800138000", "13800138000"), "隔开了": ("<input oninput=\"value = value.replace(/^(...)(....)(....)$/, '$1 $2 $3')\">", "13800138000", "138 0013 8000"),
    "加了区号": ("<input onblur=\"value = '+86 ' + value\">", "13800138000", "+86 13800138000"), "移开就清掉": ("<input onblur=\"value = ''\">", "abc", None), "截短了": ("<input oninput='value = value.slice(0, 8)'>", "EA1234567", None),
    "网页改成别的数": ("<input onblur=\"value = '1' + value\">", "500", None), "补上小数": ("<input onblur=\"value = '¥' + Number(value).toFixed(2)\">", "500", "¥500.00"), "过一会儿清空": ("<input oninput=\"setTimeout(() => { value = '' }, 200)\">", "abc", None),
    "换成了新的一格": ("<input oninput=\"const n = cloneNode(); n.value = '旧的'; this.replaceWith(n)\">", "新的", None), "换成新的一格，字还在": ("<input oninput=\"const n = cloneNode(); n.value = value; this.replaceWith(n)\">", "新的", "新的"),
    "几行字": ("<textarea></textarea>", "第一行\n第二行", "第一行\n第二行"), "网页自己画的格子": ("<div contenteditable role=textbox style='width:200px;height:30px'>旧的</div>", "新的", "新的"), "日期": ("<input type=date value=2027-01-01>", "2027-03-01", "2027-03-01"),
}


@pytest.mark.parametrize("name", CELLS)
def test_what_is_in_the_cell_after_a_fill(tool: Tool, name: str) -> None:
    """填完读回来：对得上才说做了、说现在是什么；对不上的报错，说格子里现在是什么，清单里也不留。"""
    html, value, want = CELLS[name]
    visit(tool, f"<h1>报名</h1><p><label for=c>内容</label> {html.replace('<input', '<input id=c').replace('<textarea', '<textarea id=c').replace('<div ', '<div aria-label=内容 ')}</p>")
    bad, text = tool.fill("textbox|内容.*ref", value) if name != "日期" else tool.fill(r"\[ref=\w+\].*日期|textbox|年-月-日|内容.*\]\[", value)
    filled = [(f["value"], f["read"]) for f in tool.state["filled"]]
    if want is None:
        assert bad and text.startswith("没做：") and "内容" in text and filled == [], text
    else:
        assert not bad and text.startswith(f"做了：「内容」现在是「{want}」") and filled == [(want, want)], text


def test_a_list_that_opens_while_typing(tool: Tool) -> None:
    """打了几个字弹出建议的：焦点不移开，列表还开着，回话里带着多出来的几行，接着能选。"""
    visit(tool, "<h1>地址</h1><input aria-label=城市 onblur=\"hints.innerHTML = ''\" oninput=\"hints.innerHTML = '<ul role=listbox style=position:absolute><li role=option tabindex=0 onclick=pick(this)>里昂，法国</li></ul>'\"><div id=hints></div><script>const pick = (o) => { document.querySelector('input').value = o.textContent; hints.innerHTML = '' }</script>")
    bad, text = tool.fill('textbox "城市', "里昂")
    assert not bad and "网页上多出来的" in text and "里昂，法国" in text, text
    ref = next(k for k, i in tool.state["items"].items() if i["role"] == "option")
    bad, text = tool.do("fill", {"ref": ref, "value": "里昂，法国", "basis": "said", "source": "里昂"})
    assert not bad and "选了「里昂，法国」" in text and tool.state["seen"][next(iter(tool.state["seen"]))]["value"] == "里昂，法国", text


def test_codes_and_cards_stay_out(tool: Tool) -> None:
    """密码、验证码、卡号格里的值不进页面的字、state.json、回话；连着值拼出来的那一行的名字也不留；密码点了「显示」变成平常的格子，也还盖着。密码格、上传的格子不用 fill。"""
    visit(tool, "<h1>登录</h1><table><tr><td>邮箱</td><td><input aria-label=邮箱 value=lu@example.com></td><td><input type=password aria-label=密码 value=Hx-93-secret></td><td><input aria-label=银行卡号 value=4000123412341234></td><td><input aria-label=验证码></td></tr></table><button onclick=\"document.querySelector('[type=password]').type = 'text'\">显示密码</button><input type=file aria-label=头像>")
    bad, text = tool.fill('textbox "验证码', "482913")
    assert not bad and [f["read"] for f in tool.state["filled"]] == ["（已填）"], text
    for what, use in (("密码，用 password 填", "password"), ("上传文件，用 upload", "upload")):
        bad, text = tool.fill(re.escape(what), "abc")
        assert bad and text.startswith("没做：") and use in text and tool.marks() == {"t"}, text
    tool.click('button "显示密码')
    everything = tool.shown + (tool.d / "state.json").read_text() + tool.do("look")[1]
    assert "[像密码，值不写出来" in tool.shown and "lu@example.com" in tool.shown and not any(x in everything for x in ("Hx-93-secret", "4000123412341234", "密码 Hx"))


# ───────────── 长的网页 ─────────────

def test_a_long_menu_does_not_push_the_page_out(tool: Tool) -> None:
    """侧栏很长：正文在前，侧栏折成一行；look(from) 接得上，一行不少；find 在全文里找得到。"""
    visit(tool, "<nav><ul>" + "".join(f"<li><a href=/m{k}>第 {k} 项设置</a></li>" for k in range(300)) + "</ul></nav><main><h1>隧道</h1>" + "".join(f"<p>第 {k} 条记录，指向 {k}.example.com，{'说明' * 20}</p>" for k in range(500)) + "<button>删除隧道</button></main>")
    text = tool.shown
    assert len(text) <= 26000 and text.index("隧道") < 200 and "第 1 项设置" not in text and (m := re.search(r"还剩 (\d+) 行没给，用 look\(from: (\d+)\)", text)), text[-300:]
    got, asks = text, Site.asked.count("snapshot")
    while m := re.search(r"用 look\(from: (\d+)\) 接着看", text):
        bad, text = tool.do("look", {"from": int(m[1])})
        assert not bad and text.startswith("网址：") and len(text) <= 26000
        got += text
    assert all(f"第 {k} 条记录" in got for k in range(500)) and "删除隧道" in got and (m := re.search(r"〔导航，\d+ 行，用 find 或 look\(from: (\d+)\) 看〕", got))
    assert "第 0 项设置" in tool.do("look", {"from": m[1]})[1] and Site.asked.count("snapshot") == asks
    bad, text = tool.do("find", {"text": "第 299 项"})
    assert not bad and "找到 1 处" in text and (ref := re.search(r'"第 299 项设置" \[ref=(\w+)\]', text)[1]) and tool.state["items"][ref]["to"].endswith("/m299")
    assert "没找到" in tool.do("find", {"text": "不存在的字"})[1] and tool.do("look", {"from": 99999})[0] is True


FACE = "😀"


@pytest.mark.parametrize("name,kept", [("看" * 199 + FACE + "房", "看" * 199 + FACE), ("看" * 198 + FACE + FACE, "看" * 198 + FACE + FACE), ("看房\ud83d", "看房"), ("看\0房", "看房")],
                         ids=["第 200 个字是表情", "切的地方在表情后面", "网页上本来就有半个", "有 \\0"])
def test_half_a_letter_does_not_stop_the_page(hands: Tool, name: str, kept: str) -> None:
    """按钮的名字、标题、焦点上的字在表情中间切断，或者网页上本来就有半个字：照样点得下去，state.json 里半个字、\\0 去掉。"""
    poke(f"const b = document.querySelector('button'); b.textContent = {json.dumps(name)}; b.setAttribute('aria-label', b.textContent); document.title = b.textContent; b.focus(); note.textContent += b.textContent")
    hands.do("look")
    ref, i = next((k, i) for k, i in hands.state["items"].items() if i["role"] == "button" and "提交" not in i["text"])
    assert kept in i["text"].split(" / ") and "\ufffd" not in i["text"] and json.dumps(hands.state, ensure_ascii=False).encode()
    bad, text = hands.do("click", {"ref": ref})
    assert not bad and times(hands) == 1, text


def test_a_page_cannot_be_too_long_for_the_ledger(hands: Tool) -> None:
    """标题一百多万字节、网址十万字：看得了、点得下去，留下的都截短了。"""
    poke("document.title = '长'.repeat(400000); history.replaceState(null, '', '/?q=' + 'a'.repeat(100000))")
    bad, text = hands.do("look")
    assert not bad and text.startswith("网址：") and len(text) <= 26000
    bad, text = hands.do("click", {"ref": next(k for k, i in hands.state["items"].items() if i["role"] == "button" and "提交" not in i["text"])})
    assert not bad and times(hands) == 1, text[:300]
    assert hands.state["title"] == "长" * 300 and len(hands.state["url"]) == 20000


def test_what_is_hidden_is_put_back(hands: Tool) -> None:
    """看的时候先藏起来的字，看到一半按了停：下一次看先放回去，不会一直少着。"""
    poke("document.body.insertAdjacentHTML('beforeend', '<p id=dim style=\"color:#fff\">看不见的一句</p>')")
    Site.on["snapshot"] = hold = Hold()
    hands.send(9, "look", {})
    assert hold.came.wait(20)
    hands.stop(9)
    hold.go()
    assert "看不见的一句" not in hands.do("look")[1]
    poke("if (document.querySelector('#dim').textContent !== '看不见的一句') throw 1")


def test_chrome_has_no_window(site: str, home: Path, tmp_path: Path) -> None:  # noqa: F811
    """Chrome 一个窗口都没有：叫系统开一个，再来一次；还不行就把原话报出来。"""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/open").write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/opened\n')
    (tmp_path / "bin/open").chmod(0o755)
    (tmp_path / "run").mkdir()
    answers = [{"error": "No current window"}, {}]
    Site.on["tabs.new"] = lambda: answers.pop(0) if answers else {"error": "No current window"}
    t = Tool(tmp_path / "run", home, ERRAND_BIN=str(tmp_path / "bin"))
    bad, text = t.do("open", {"url": site})
    t.close()
    assert not bad and "预约看房" in text and (tmp_path / "opened").read_text() == f"-a Google Chrome {site}\n"
    (tmp_path / "again").mkdir()
    t = Tool(tmp_path / "again", home, ERRAND_BIN=str(tmp_path / "bin"))
    bad, text = t.do("open", {"url": site})
    t.close()
    assert bad and text.startswith("没做：") and "No current window" in text
