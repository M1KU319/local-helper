"""./do 的浏览器工具在几种少见的网页上：表单没写怎么交、两格一样的名字、网页改了填的值、一选就交、付款框嵌在别的网页里、很大的网页、各种写法的颜色、网页组件（影子 DOM）、只有图标的按钮、滚着才出来的长表。
浏览器工具是真的，浏览器是不露面的 WKWebView，关卡写的那一行由测试照约定写（test_errand_browser.Tool）；网页是编的，网站收到什么记在 Site.got 里。不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import ERRAND, home  # noqa: F401
from test_errand_browser import Tool

HEAD = "<!doctype html><meta charset=utf-8>"
PAGES = {
    "/spa": HEAD + """<title>报名</title><h1>报名表</h1><form id=f><label>姓名 * <input name=who required></label><label>证件号码 * <input name=no required></label><button>申请</button></form>
<script>f.onsubmit = async (e) => { e.preventDefault(); await fetch('/send', {method: 'POST', body: new URLSearchParams(new FormData(f))}); document.body.innerHTML = '<h1>收到了</h1>' }</script>""",
    "/cut": HEAD + """<title>报名</title><h1>报名表</h1><form method=post action=/send><label>护照号码 * <input name=no required oninput="value = value.slice(0, 8)"></label><label>手机号码 <input name=tel oninput="value = value.replace(/(...)(....)(....)/, '$1 $2 $3')"></label>
<label>姓名 <input name=who></label><button>提交</button></form>""",
    "/check": HEAD + "<title>核对</title><h1>核对</h1><table><tr><th>项目</th><th>内容</th></tr><tr><td>姓名</td><td>郑小满</td></tr><tr><td>护照号码</td><td>ZX90817</td></tr></table><dl><dt>出发日期</dt><dd>2027-03-01</dd></dl>",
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
    "/reset": HEAD + """<title>预约</title><h1>选时间</h1><form action=/reset><label>国家 <select name=c onchange="this.form.submit()"><option>中国</option><option>法国</option></select></label></form>""",
    "/list": HEAD + "<title>设置</title><nav><ul>" + "".join(f"<li><a href=/m{k}>第 {k} 项</a></li>" for k in range(300)) + "</ul></nav><main><h1>记录</h1><table>" + "".join(f"<tr onclick='1'><td>记录 {k}</td><td>提交以后不能修改第 {k} 条</td><td><button>改</button></td></tr>" for k in range(300)) + "</table></main>",
    "/again": HEAD + """<title>预约</title><h1>选时间</h1><form action=/again><label>国家 <select name=c onchange="this.form.submit()"><option value="">请选择</option><option>法国</option></select></label><label>城市 <input name=city></label></form>
<script>document.querySelector('select').value = new URLSearchParams(location.search).get('c') ?? ''</script>""",
}


class Site(BaseHTTPRequestHandler):
    got: list[dict] = []
    seen: list[str] = []                                # 来要过的每一页

    def do_GET(self) -> None:
        Site.seen.append(self.path)
        self.reply(PAGES[self.path.split("?")[0]])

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
def visit(home: Path, tmp_path: Path, monkeypatch):  # noqa: F811
    """visit(哪一页)：打开这一页。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.delenv("ERRAND_STUB", raising=False)
    Site.got, Site.seen = [], []
    (tmp_path / "run").mkdir()
    t = Tool(tmp_path / "run", home, ERRAND_SHUT=str(tmp_path / "shut"))

    def go(path: str) -> Tool:
        bad, text = t.do("open", {"url": f"http://127.0.0.1:{server.server_port}{path}"})
        assert not bad, text
        return t
    yield go
    t.close()
    server.shutdown()


def test_the_browser_goes_only_where_the_gate_looked(visit) -> None:
    """浏览器把网址读成了另一个网站（127.1 就是 127.0.0.1）：不是关卡看的那个，不去。"""
    t = visit("/spa")
    n, url = len(Site.seen), t.state["url"].replace("127.0.0.1", "127.1")
    bad, text = t.do("open", {"url": url})
    assert bad and text.startswith("没做：") and "127.0.0.1" in text and "127.1" in text and len(Site.seen) == n and t.marks() == {"t"}, text


def test_a_form_that_does_not_say_how_it_is_sent(visit) -> None:
    """很多网页的表单不写 method，交的动作在脚本里：告诉关卡这个按钮交这张表、没写怎么交、交到哪个网站。"""
    t = visit("/spa")
    button = next(i for i in t.state["items"].values() if i["role"] == "button")
    assert button["sends"] is True and button["form"] == {"method": None, "host": "127.0.0.1"} and Site.got == []
    assert not t.fill('textbox "姓名', "郑小满")[0] and not t.fill('textbox "证件号码', "ZX90817")[0]
    bad, text = t.click('button "申请"')
    assert not bad and "收到了" in text and Site.got == [{"who": ["郑小满"], "no": ["ZX90817"]}], text


def test_a_table_is_quoted_by_the_row(visit, monkeypatch) -> None:
    """核对页的表格：判的模型把挨着的两格引成「标签 | 值」，浏览器存下的字里认得出；值写错了的不认。"""
    monkeypatch.syspath_prepend(str(ERRAND))
    import check
    t = visit("/check")
    words = t.state["text"]
    assert all(check.cited(q, words) for q in ("姓名 | 郑小满", "| 护照号码 | ZX90817 |", "姓名：郑小满", "出发日期\t2027-03-01")) and not check.cited("姓名 | 郑大满", words) and not check.cited("姓名 | ZX90817", words), words


def test_two_cells_with_one_name(visit) -> None:
    """两位旅客两个「姓名」，网页上的名字、标签都一样：各是各的一格，说得出是第几个；加一行、删一行以后也不串。"""
    t = visit("/two")
    put = lambda n, name: t.do("fill", {"ref": re.findall(r'textbox "姓名[^\n]*?\[ref=(\w+)\]', t.shown)[n], "value": name, "basis": "said", "source": name})          # noqa: E731
    seen = lambda: [(x["nth"], x["value"]) for x in t.state["seen"].values()]          # noqa: E731
    assert "同名的第 2 个" in t.shown and "姓名（第 2 个）" in put(1, "何大川")[1] and seen() == [("（第 1 个）", ""), ("（第 2 个）", "何大川")]
    t.do("look")
    assert "姓名（第 1 个）" in put(0, "郑小满")[1] and seen() == [("（第 1 个）", "郑小满"), ("（第 2 个）", "何大川")]
    assert "网页变了" in t.click("加一位")[1] and seen()[2] == ("（第 3 个）", "")
    assert not put(2, "江一帆")[0]
    t.do("look")
    t.click("删第一位")
    assert seen() == [("（第 1 个）", "何大川"), ("（第 2 个）", "江一帆")]
    t.click("提交订单")
    assert Site.got == [{"name[]": ["何大川", "江一帆"]}]


@pytest.mark.parametrize("path", ["/sexes", "/drawn"])
def test_two_groups_of_choices_with_one_name(visit, path: str) -> None:
    """两组单选都叫「性别」：网页给了 name 的照它分开，没给的照第几组分开。"""
    t = visit(path)
    a, _, _, b = re.findall(r'radio "(?:男|女)[^\n]*?\[ref=(\w+)\]', t.shown)
    first, second = t.do("fill", {"ref": a, "value": "男", "basis": "said", "source": "第一位是男"}), t.do("fill", {"ref": b, "value": "女", "basis": "said", "source": "第二位是女"})
    assert not first[0] and not second[0] and "性别（第 2 个）" in second[1], (first, second)
    t.do("look")
    assert [(x["label"], x["value"]) for x in t.state["seen"].values()] == [("性别", "男"), ("性别", "女")]


@pytest.mark.parametrize("path,cell", [("/jump", 'combobox "时间'), ("/tap", 'radio "上午'), ("/quiet", 'combobox "时间')])
def test_a_choice_that_submits_by_itself(visit, path: str, cell: str) -> None:
    """一选就自己交的下拉、单选：填完说得出网页自己走了、没有按按钮，留给关卡的那一笔写着 left。"""
    t = visit(path)
    bad, text = t.fill(cell, "上午")
    assert not bad and text.startswith("做了：") and "网页自己走了" in text and "已收到" in text and len(Site.got) == 1, text
    assert [(f["value"], f["left"]) for f in t.state["filled"]] == [("上午", True)]


def test_a_choice_that_comes_back_empty(visit) -> None:
    """一选网页就重新装了一遍，这一格又空了：没填进去，还是交上去以后换了张新的，看不出，不说没填上，也不说还没交。"""
    t = visit("/blank")
    bad, text = t.fill('combobox "时间', "上午")
    assert not bad and "网页自己走了" in text and "又是空的" in text and "可能已经交上去了" in text and t.state["filled"][0]["left"] is True, text


def test_a_choice_that_comes_back_as_something_else(visit) -> None:
    """一选网页就重新装了一遍，这一格又变回了原来的：不说选上了，说现在是什么。"""
    t = visit("/reset")
    bad, text = t.fill('combobox "国家', "法国")
    assert not bad and "网页自己走了" in text and "现在这一格是「中国」" in text and "现在是「法国」" not in text and t.state["filled"][0]["left"] is True, text


def test_a_choice_that_loads_the_same_page_again(visit) -> None:
    """一选就把这一页重新装一遍的（选了国家才出城市）：不是走了，照样算填上了。"""
    t = visit("/again")
    bad, text = t.fill('combobox "国家', "法国")
    assert not bad and text.startswith("做了：「国家」现在是「法国」") and "还是这一页" in text and "自己走了" not in text and "left" not in t.state["filled"][0], text
    assert not t.fill('textbox "城市', "里昂")[0] and [x["value"] for x in t.state["seen"].values()] == ["法国", "里昂"]


def test_what_the_page_made_of_a_value(visit) -> None:
    """格子只收 8 位，护照号被截短了：报错，说格子里现在是什么，不算填上了。只是隔开了、写法换了的算填上了。"""
    t = visit("/cut")
    bad, text = t.fill('textbox "护照号码', "EA1234567")
    assert bad and text.startswith("没做：「护照号码」要填的是「EA1234567」，格子里现在是「EA123456」") and t.state["filled"] == [], text
    t.do("look")
    assert "现在是「138 0013 8000」（网页把「13800138000」改成了这样）" in t.fill('textbox "手机号码', "13800138000")[1] and not t.fill('textbox "姓名', "郑小满")[0]
    assert [(f["label"], f["value"], f["read"]) for f in t.state["filled"]] == [("手机号码", "138 0013 8000", "138 0013 8000"), ("姓名", "郑小满", "郑小满")]


def test_a_big_page(visit) -> None:
    """两千多样东西的一页：每一样都认得，几秒钟看完，留给关卡的那一份不超过 5 MB。"""
    t = visit("/list")
    at = time.monotonic()
    bad, text = t.do("look")
    took, size = time.monotonic() - at, (t.d / "state.json").stat().st_size
    print(f"{len(t.state['items'])} 样，{took:.1f} 秒，state.json {size} 字节")
    assert not bad and len(t.state["items"]) > 2000 and took < 15 and size < 5_000_000
    bad, text = t.do("find", {"text": "记录 299"})
    assert not bad and "不能修改第 299 条" in text
    json.dumps(t.state, ensure_ascii=False).encode()


# ───────────── 人看得见的，它也看得见 ─────────────

COLORS = {      # 底、看得见的字、和底一样的字
    "rgb": ("rgb(255 255 255)", "#111", "rgb(254, 254, 254)"), "hsl": ("hsl(210 40% 98%)", "hsl(222 47% 11%)", "hsl(210 40% 98%)"), "hwb": ("hwb(0 100% 0%)", "hwb(0 5% 95%)", "hwb(0 99% 0%)"),
    "oklch": ("oklch(1 0 0)", "oklch(0.145 0 0)", "oklch(0.995 0 0)"), "oklab": ("oklab(1 0 0)", "oklab(0.2 0 0)", "oklab(0.995 0 0)"), "lab": ("lab(100 0 0)", "lab(10 0 0)", "lab(99.5 0 0)"), "lch": ("lch(100 0 0)", "lch(10 0 0)", "lch(99.5 0 0)"),
    "p3": ("color(display-p3 1 1 1)", "color(display-p3 0.1 0.1 0.1)", "color(display-p3 0.99 0.99 0.99)"), "srgb": ("color(srgb 1 1 1)", "color(srgb 0 0 0)", "color(srgb 0.99 0.99 0.99)"), "mix": ("color-mix(in oklab, white, black 1%)", "color-mix(in oklab, white, black 90%)", "color-mix(in oklab, white, black 1%)"),
    "深色的底": ("oklch(0.145 0 0)", "oklch(0.985 0 0)", "oklch(0.15 0 0)"),
}


def drawn(name: str, body: str, style: str = "", head: str = "") -> str:
    """编一页，返回它的路径。"""
    PAGES[f"/{name}"] = HEAD + f"<title>编的一页</title>{head}<style>{style}</style><h1>见：标题</h1><p>见：第一段</p><p>见：第二段</p>{body}"
    return f"/{name}"


@pytest.mark.parametrize("name", COLORS)
def test_every_way_to_write_a_color(visit, name: str) -> None:
    """颜色用什么写法都一样：看得见的都在，和底一个颜色的拿掉。"""
    ground, ink, same = COLORS[name]
    t = visit(drawn("colors", f"<p style='color:{same}'>藏：和底一样</p><div><p>见：没写底色的一层里面</p></div>", f"body {{ background: {ground}; color: {ink} }}"))
    assert t.shown.count("见：") == 4 and "藏：" not in t.shown + t.state["text"], t.shown


UNSURE = {      # 看不准的，一个字都不拿
    "底是半透明的": "<div style='background:rgb(255 255 255 / 50%)'><p style='color:#fff'>见：这一句</p></div>", "半透明的 oklch": "<div style='background:oklch(1 0 0 / 0.5)'><p style='color:#fff'>见：这一句</p></div>",
    "底是渐变": "<div style='background:linear-gradient(#fff, #fff)'><p style='color:#fff'>见：这一句</p></div>", "压在图上": "<div style='position:relative;height:40px'><canvas style='position:absolute;inset:0;width:100%;height:40px'></canvas><p style='position:relative;color:#fff'>见：这一句</p></div>",
    "渐变的大字": "<p style='color:transparent;background:linear-gradient(red, blue);-webkit-background-clip:text;background-clip:text'>见：这一句</p>", "渐变的大字，另一种写法": "<p style='-webkit-text-fill-color:transparent;background:linear-gradient(red, blue);-webkit-background-clip:text'>见：这一句</p>",
    "字的颜色另写的": "<p style='color:#fff;-webkit-text-fill-color:#111'>见：这一句</p>",
}


@pytest.mark.parametrize("name", UNSURE)
def test_not_sure_is_seen(visit, name: str) -> None:
    """底看不准的、字是渐变画出来的：当看得见。"""
    t = visit(drawn("unsure", UNSURE[name] + "<p style='color:#fff'>藏：白底白字</p>"))
    assert "见：这一句" in t.shown and "藏：" not in t.shown, t.shown


@pytest.mark.parametrize("how", ["<meta name=color-scheme content=dark>", "<style>:root { color-scheme: dark }</style>"])
def test_a_dark_page_without_a_color(visit, how: str) -> None:
    """网页说自己是深色的、没写底色：底是浏览器给的深色，白字看得见。"""
    t = visit(drawn("dark", "<p style='color:#fff'>见：白字</p><p style='color:Canvas'>藏：和底一样</p>", "", how))
    assert t.shown.count("见：") == 4 and "藏：" not in t.shown, t.shown


def test_most_of_the_page_cannot_be_unseen(visit) -> None:
    """照颜色判，一半以上都看不见：是认错了（这一页是反着混出来的颜色），一段都不拿。移出屏幕的照样拿。"""
    t = visit(drawn("blend", "<label>见：姓名 <input></label><p style='position:absolute;left:-9999px'>藏：移出屏幕</p><p style='font-size:0'>藏：零号字</p>", "body { background: #fff } h1, p, label { color: #fff; mix-blend-mode: difference }"))
    assert t.shown.count("见：") == 5 and "藏：" not in t.shown, t.shown            # 格子的名字又算一处


PARTS = """<shop-pay><p slot=note>见：付款以后不退款。</p></shop-pay><form action=/send><x-key>提交订单</x-key></form><script>
const part = (name, html) => customElements.define(name, class extends HTMLElement { constructor() { super(); this.attachShadow({ mode: 'open' }).innerHTML = html } });
part('x-sum', '<style>:host { display: contents }</style><span>见：合计</span> <b>¥1,900</b>');
part('x-key', '<button type=button><slot></slot></button>');
part('shop-pay', '<h2>见：结账</h2><x-sum></x-sum><p style="color:#fff">藏：白字</p><form><slot name=note></slot><label>见：备注 <input></label><button>见：确认付款</button></form><select><option>请选择</option>' + '<option>一项</option>'.repeat(50) + '</select>')</script>"""


def test_the_parts_a_page_is_made_of(visit) -> None:
    """网页组件里的：写着的钱、不退款、大标题、付款按钮边上的几句都看得见；藏着的字拿掉，看完放回去；长的下拉收起来；组件里的按钮知道自己在外面哪张表单里。"""
    t = visit(drawn("parts", PARTS))
    st, key = t.state, {i["text"]: i for i in t.state["items"].values() if i["role"] == "button"}
    assert st["terms"] == ["见：付款以后不退款。", "见：合计 ¥1,900"] and "见：结账" in st["heads"]
    assert "见：付款以后不退款。" in key["见：确认付款"]["words"] and "提交订单" in json.loads(key["提交订单"]["sig"])["text"] and key["提交订单"]["form"] and key["提交订单"]["box"] != key["见：确认付款"]["box"]
    assert "藏：" not in t.shown and "共 51 项" in t.shown and 'option "一项' not in t.shown, t.shown
    left = "document.querySelector('shop-pay').shadowRoot"
    PAGES["/parts"] += f"<button onclick=\"document.title = {left}.querySelector('p').textContent + {left}.querySelectorAll('[aria-hidden]').length\">看看</button>"
    t = visit("/parts")
    t.click('button "看看')
    assert t.state["title"] == "藏：白字0"


def test_a_page_inside_the_page(visit) -> None:
    """同一个网站嵌进来的一页：看的时候里面藏着的字也拿掉，看完放回去。"""
    PAGES["/inner"] = HEAD + "<p>见：里面</p><p>见：里面二</p><p id=x style='position:absolute;left:-9999px'>藏：里面的</p><script>new MutationObserver((all) => all.forEach(() => { parent.saw.textContent += '[' + x.textContent + ']' })).observe(x, { characterData: true, subtree: true })</script>"
    t = visit(drawn("frames", "<p id=saw></p><iframe src=/inner></iframe>"))
    time.sleep(0.5)
    assert "[藏：里面的]" in t.do("look")[1]


def test_buttons_without_words(visit) -> None:
    """只有图标的按钮：图标在代码里叫什么写在边上，不算网页上写的字；写着 role=presentation 却点得动的，也有编号。"""
    t = visit(drawn("icons", """<button onclick="document.title = '删了'"><svg class="h-4 lucide lucide-trash-2" width=9 height=9></svg></button><button><svg width=9 height=9><use href="#i-send"/></svg></button><button><i class="fa fa-download"></i></button>
<button aria-label=关闭><i class="fa fa-times"></i></button><button><svg width=9 height=9></svg></button><button><img src="/img/print-order.png?v=2"></button><div role=presentation onclick="document.title = '展开了'">见：展开</div>"""))
    notes = re.findall(r"button .*?\[(没有字.*?)\]", t.shown)
    assert [x.removeprefix("没有字，图标在代码里叫 ").split("；")[0] for x in notes] == ["lucide-trash-2", "i-send", "fa-download", "没有字", "print-order"] and "没有字" not in t.state["text"], t.shown
    assert "网页变了" in t.click("lucide-trash-2")[1] and t.state["title"] == "删了"
    assert "网页变了" in t.click("generic .*: 见：展开")[1] and t.state["title"] == "展开了"


def test_an_icon_in_a_row(visit) -> None:
    """一张表每一行一个图标，没写名字：样式名、data-、onclick 里写着什么，和那一行的字都写在边上。写了 onclick、鼠标移上去不变成手的也有编号，看完样子放回去。"""
    icon = "display:inline-block;width:20px;height:20px;background:#09f"
    rows = "".join(f"<tr><td>{who}</td><td>{day}</td><td><i class='h-4 btn-del' style='{icon}' onclick='gone(this)'></i> <span class='flex css-1a2b' data-id=8812 data-tip=改名 style='{icon};cursor:pointer'></span></td></tr>" for who, day in (("见：陆小满", "见：周一"), ("见：周野", "见：周二")))
    t = visit(drawn("rows", f"<table>{rows}</table><div style='{icon}' onclick='app.share(1)'></div><input type=password value=Kx7pQ9z><i style='{icon}' id=x onclick='document.title = x.getAttribute(\"style\")'></i><script>function gone(e) {{ e.closest('tr').remove() }}</script>"))
    notes = re.findall(r"\[(没有字.*?)\]", t.shown)
    assert notes[:4] == ["没有字，代码里写着 btn-del gone；旁边写着「见：陆小满 见：周一」", "没有字，代码里写着 改名；旁边写着「见：陆小满 见：周一」", "没有字，代码里写着 btn-del gone；旁边写着「见：周野 见：周二」", "没有字，代码里写着 改名；旁边写着「见：周野 见：周二」"], t.shown
    assert notes[4].startswith("没有字，代码里写着 share") and "Kx7pQ9z" not in t.shown, t.shown
    text = t.click("btn-del gone；旁边写着「见：周野")[1]
    assert "网页变了" in text and "周野" not in text and "见：陆小满" in text
    t.click(r"\[ref=\w+\]\[没有字(?!.*(?:btn-del|改名|share))")
    assert "inline-block" in t.state["title"] and "cursor" not in t.state["title"]


def test_which_row_it_is_in(visit) -> None:
    """一行一个「删除」：state 里记着它那一行、那一条、那张卡片里别的字，关卡靠它分得出删的是哪一个。没有字的，图标叫什么也记着。快照里不写。"""
    key = "<button class=btn-del><i class='fa fa-trash'></i></button>"
    t = visit(drawn("where", f"""<table><tr><th>名字</th><th>哪天</th><th></th></tr><tr><td>见：生产</td><td>2024-01-02</td><td><button>删表</button> <a href=/x>改</a></td></tr><tr><td><label><input type=checkbox> 见：旧测试</label></td><td>2023-03-04</td><td>{key}</td></tr></table>
<ul><li><b>见：甲</b><div class=menu><ul><li><button>删条</button></li></ul></div><script>1</script><p style="display:none">没画出来</p></li></ul>
<section><div class="card a"><h3>见：蓝卡</h3><p>建于五月</p><div><button>删卡</button></div></div><div class="card"><h3>见：红卡</h3><div><button>删卡二</button></div></div></section>
<form><p>见：一大段说明{"，很长很长" * 100}</p><label>名字 <input name=who></label><button>保存</button></form><ul role=listbox><li role=option onclick="1">见：整行都能点</li></ul>"""))
    row = {i["text"] or i["icon"]: i["row"] for i in t.state["items"].values() if i["role"] in ("button", "checkbox", "option", "link")}
    assert row == {"删表": "见：生产 2024-01-02 改", "改": "见：生产 2024-01-02 删表", "见：旧测试": "2023-03-04", "fa-trash": "见：旧测试 2023-03-04", "删条": "见：甲", "删卡": "见：蓝卡 建于五月", "删卡二": "见：红卡", "保存": "", "见：整行都能点": ""}, row
    [bin_] = [i for i in t.state["items"].values() if i["icon"] and i["role"] == "button"]
    assert (bin_["text"], bin_["icon"], bin_["code"]) == ("", "fa-trash", "") and all(i["icon"] == i["code"] == "" for i in t.state["items"].values() if i["text"] and i["role"] == "button")


def test_words_split_over_a_few_lines(visit) -> None:
    """一句话里夹着加粗、链接，表格的几格：快照里是挨着的几行，连起来找得到；隔得远的不算。"""
    t = visit(drawn("split", "<p>签证<b>费用</b>：每人 <a href=/x>60 英镑</a></p><table><tr><td>合计</td><td>（含税）</td><td>1900</td></tr></table>" + "<p>别的</p>" * 12 + "<p>尾款</p>"))
    for words, line in (("签证费用", "签证"), ("签证费用：每人60英镑", "60 英镑"), ("合计 1900", "合计"), ("每人 60", "每人")):
        said = t.do("find", {"text": words})[1]
        assert "没找到" not in said and line in said, said
    assert "没找到" in t.do("find", {"text": "合计 尾款"})[1] and "没找到" in t.do("find", {"text": "：”"})[1]


ROWS = """<h1 style="position:absolute;left:-9999px">藏：大标题</h1><div id=box style="height:200px;overflow:auto"><div id=all style="height:20000px;position:relative"></div><p style="color:#fff;height:20px;margin:0">藏：最底下一句</p></div><script>
const draw = () => { const k = Math.min(988, Math.floor(box.scrollTop / 20)); all.innerHTML = Array.from({ length: 12 }, (_, n) => `<div style="position:absolute;top:${(k + n) * 20}px">第 ${k + n + 1} 把</div>`).join('') }; box.onscroll = draw; draw()</script>"""
MORE = """<div id=all></div><script>let n = 0; const add = () => { for (let k = 0; k < 100 && n < 250; k++) all.insertAdjacentHTML('beforeend', `<p>第 ${++n} 封</p>`) }; add();
onscroll = () => { if (scrollY + innerHeight > document.documentElement.scrollHeight - 50) add() }</script>"""


def test_a_long_list_that_is_drawn_as_it_scrolls(visit) -> None:
    """只画出露着的那几行的长表：说后面还有、没看完，不说没有；一屏一屏滚着看，只给多出来的，往回也行，到头了照实说。"""
    t = visit(drawn("rows", ROWS))
    assert "「第 12 把」往下还有" in t.shown and "往上还有" not in t.shown and "藏：" not in t.shown + str(t.state["heads"])
    said = t.do("find", {"text": "第 15 把"})[1]
    assert "没找到" in said and "「第 12 把」往下还有" in said and "这一页里还有能往下滚的长块 1 处，那里面的没算在内" in said, said
    t.do("look")
    said = t.do("scroll", {"to": "down"})[1]
    assert said.startswith("网址：") and "〔往下滚了一屏，上面下面都还有。多出来 9 行" in said and "第 21 把" in said and "第 12 把\n" not in said and "见：标题" not in said, said
    row = t.ref("第 21 把")
    for _ in range(3):
        said = t.do("scroll", {"to": "down", "ref": row})[1]
        row = t.ref("第 \\d+ 把")
    assert "往上还有" in said and "往下还有" in said, said
    assert "〔往上滚了一屏" in t.do("scroll", {"to": "up"})[1] and "到底了。多出来" in t.do("scroll", {"to": "bottom"})[1] and "第 1000 把" in t.shown
    assert "〔滚不动，到底了。没有多出来的〕" in t.do("scroll", {"to": "down"})[1]
    assert "滚到了最上面，到顶了" in t.do("scroll", {"to": "top"})[1] and "第 1 把" in t.shown
    bad, said = t.do("scroll", {"to": "down", "ref": "e9999"})
    assert bad and "e9999 是上一次快照里的编号" in said


def test_a_list_that_loads_more(visit) -> None:
    """滚到底才接着加载的：一批一批看到底，到头了照实说。"""
    t = visit(drawn("more", MORE))
    assert "第 100 封" in t.shown and "第 101 封" not in t.shown and "能往下滚" not in t.do("find", {"text": "第 101 封"})[1]          # 整页比窗口高，几乎每一页都是：不提
    for old, new in ((100, 200), (200, 250)):
        said = t.do("scroll", {"to": "bottom"})[1]
        assert f"第 {old + 1} 封" in said and f"第 {new} 封" in said and f"第 {old} 封" not in said, said
    t.do("scroll", {"to": "bottom"})
    assert "到底了。没有多出来的" in t.do("scroll", {"to": "bottom"})[1] and "没点开的" not in t.do("find", {"text": "第 300 封"})[1]


SHUT = """<button aria-expanded=false onclick="this.setAttribute('aria-expanded', 'true'); m.hidden = false">操作</button><div id=m hidden><a href=/x>下载</a></div><details><summary>更多</summary><p>导出</p></details><div role=tab aria-selected=false>历史</div>"""


def test_what_was_not_opened(visit) -> None:
    """要找的在没点开的菜单里：说没找到的时候，写明哪几处没点开；点开以后找得到。"""
    t = visit(drawn("shut", SHUT))
    assert "没点开的 3 处（「操作」「更多」「历史」）" in t.do("find", {"text": "下载"})[1]
    t.do("look")
    t.click('button "操作')
    assert "找到 1 处「下载」" in t.do("find", {"text": "下载"})[1] and "没点开的 2 处" in t.do("find", {"text": "退款"})[1]


KEYS = """<form id=f onsubmit="event.preventDefault(); out.textContent = '搜了 ' + q.value"><input id=q aria-label=搜索></form><div id=box contenteditable aria-label=写给房东 role=textbox onkeydown="if (event.key === 'Enter') { event.preventDefault(); out.textContent += '｜发了 ' + this.innerText; this.innerText = '' }"></div>
<p id=out></p><div id=top role=dialog tabindex=-1 onkeydown="if (event.key === 'Escape') this.remove()"><p>见：盖着的一层</p></div><ul role=listbox tabindex=0 aria-label=城市 onkeydown="if (event.key === 'ArrowDown') now.textContent = '上海'"><li role=option id=now>北京</li></ul>"""


def test_a_key(visit) -> None:
    """只认回车的搜索框、聊天框，按 Escape 才关的一层，方向键挪的列表：在那一样东西上按得到，说网页变没变；要号，一次一个。"""
    t = visit(drawn("keys", KEYS))
    t.fill('textbox "搜索', "图书馆")
    args = t.gate("press", {"ref": t.ref('textbox "搜索'), "key": "Enter"})
    said = t.call("press", args)[1]
    assert said.startswith("做了：在「搜索」里按了 Enter，网页变了") and "搜了 图书馆" in said and t.marks() == {"t", "hand"} and t.did()["changed"] is True, said
    assert "已经用过" in t.call("press", args)[1]
    t.fill('textbox "写给房东', "周六能看房吗")
    assert "发了 周六能看房吗" in t.do("press", {"ref": t.ref('textbox "写给房东'), "key": "Enter"})[1]
    assert "盖着的一层" not in t.do("press", {"ref": t.ref("dialog"), "key": "Escape"})[1].split("现在的页面")[1]
    assert "上海" in t.do("press", {"ref": t.ref('listbox "城市'), "key": "ArrowDown"})[1]
    assert "网页看着没有变化" in t.do("press", {"ref": t.ref('textbox "搜索'), "key": "Tab"})[1]


def test_he_closed_the_tab(visit, tmp_path: Path) -> None:
    """他把那一页关了：照实说，给出重新打开的网址，不说认不出、不报英文的错。"""
    t = visit("/spa")
    (tmp_path / "shut").touch()
    for bad, said in (t.do("look"), t.fill('textbox "姓名', "李四"), t.click('button "申请'), t.do("answer", {"ok": True})):
        assert bad and said.startswith("没做：那一页已经关了") and "/spa。还要用的话，用 open 重新打开" in said, said


def test_an_item_of_a_long_choice(visit) -> None:
    """四十项以上的下拉没列在页面里：找得到，说在哪个下拉里。"""
    t = visit(drawn("choice", "<p>去过赞比亚的另填一张</p><label>国家 <select><option>请选择</option>" + "".join(f"<option>第 {k} 国</option>" for k in range(60)) + "<option>赞比亚</option><option>津巴布韦</option></select></label>"))
    one, both, none = (t.do("find", {"text": x})[1] for x in ("津巴布韦", "赞比亚", "火星"))
    assert "「国家」[ref=" in one and "这个下拉里有：津巴布韦" in one and "没找到" not in one
    assert "这个下拉里有：赞比亚" in both and "找到 1 处" in both and "另填一张" in both and "没找到" in none


def test_what_is_written_on_a_picture(visit) -> None:
    """字画在图上的：说这里读不到，不当没有；写了说明的、小的不说。"""
    t = visit(drawn("poster", "<canvas width=400 height=300></canvas><canvas width=20 height=20></canvas><img alt=海报 src=/x.png style='width:300px;height:300px'>"))
    assert "有 1 张大图（最大的 400×300）没写说明" in t.shown and "海报" in t.shown, t.shown
    assert "大图" in t.do("find", {"text": "票价"})[1]


def test_the_tab_goes_away_after_it_was_filled(visit, tmp_path: Path) -> None:
    """填上以后、还没看那一眼，那一页关了：说不知道，不说没做。"""
    t = visit("/spa")
    t.send(9, "fill", t.gate("fill", {"ref": t.ref('textbox "姓名'), "value": "李四", "basis": "said", "source": "李四"}))
    while "hand" not in t.marks():
        time.sleep(0.02)
    time.sleep(0.3)
    (tmp_path / "shut").touch()
    said = t.got()[2]
    assert said.startswith("不知道：那一页已经关了") and "missed" not in t.marks(), said


NOTE = "onclick=\"note.textContent = '点到了 ' + (this.closest('li')?.firstChild.data ?? '')\""
JUMPY = {                                                            # 一直在变的网页：正文、要点的、试几次以内点得到
    "大标题里的人数": (f"<h2>在线</h2><script>document.querySelector('h1').innerHTML = '在线 <span id=k>998</span> 人'; setInterval(() => {{ k.textContent = (+k.textContent.replace(',', '') + 1).toLocaleString('en') }}, 300)</script><button {NOTE}>下载</button>", 'button "下载', 1),
    "大标题是倒计时": (f"<script>let s = 1800; const go = () => {{ s--; document.querySelector('h1').textContent = (s / 60 | 0) + ':' + String(s % 60).padStart(2, '0') }}; go(); setInterval(go, 300)</script><button {NOTE}>下载</button>", 'button "下载', 1),
    "窗口标题在闪": (f"<script>document.querySelector('h1').remove(); let f = 0; setInterval(() => {{ document.title = (f ^= 1) ? '【新消息】客服' : '客服' }}, 400)</script><button {NOTE}>下载</button>", 'button "下载', 2),
    "按钮上的数在跳": (f"<button id=b {NOTE}>赞 1024</button><script>let f = 1024; setInterval(() => {{ b.textContent = `赞 ${{++f}}` }}, 300)</script>", 'button "赞', 1),
    "网址里有时间": (f"<button {NOTE}>下载</button><script>const go = () => history.replaceState(null, '', '?t=' + Date.now()); go(); setInterval(go, 400)</script>", 'button "下载', 1),
    "列表一直重画": (f"<div id=l></div><script>const d = () => {{ l.innerHTML = `<ul><li>订单甲 <button>下载</button></li><li>订单乙 <button>下载</button></li></ul>` }}; d(); setInterval(d, 700); l.onclick = (e) => {{ note.textContent = '点到了 ' + e.target.closest('li').firstChild.data }}</script>", 'button "下载', 1),
}


@pytest.mark.parametrize("name", JUMPY)
def test_a_page_that_never_holds_still(visit, name: str) -> None:
    """数一直在跳、标题在闪、列表每秒重画：还是那个按钮，点得到；别的字变了的最多提醒一次。"""
    body, what, most = JUMPY[name]
    t = visit(drawn("jumpy", body + "<p id=note>没点</p>"))
    for n in range(1, 5):
        args = t.gate("click", {"ref": t.ref(what)})
        time.sleep(1.2)                                               # 模型想一下、关卡跑一下
        bad, text = t.call("click", args)
        if not bad:
            break
        t.do("look")
    assert not bad and n <= most and "点到了" in t.do("look")[1] and ("重画" not in name or "点到了 订单甲" in t.shown), (n, text)


LATER = "<div id=l></div><p id=note>没点</p><script>const d = (...all) => {{ l.innerHTML = '<ul>' + all.map((n) => `<li>订单 ${{n}} <button>取消</button></li>`).join('') + '</ul>' }}; d({0}); l.onclick = (e) => {{ note.textContent = '点到了 ' + e.target.closest('li').firstChild.data }}; setTimeout(() => d({1}), 2500)</script>"


def test_the_words_of_a_page_are_kept_as_written(visit) -> None:
    """字里有「: 」「 #」、引号的，快照会在外面多套一层引号：存下来的一行和网页上的一字不差，页名、边上的字也是。"""
    values = ["3 幢: 502 室", "Flat 5: 27 Alder Road", 'call "Ann" first: ok', "it's #4: rear", "'quoted': yes", "C:\\tmp\\x: 1", "[1] 见: 附注", "/tmp/a: b/", "8821", "平常的"]
    cells = "".join(f"<tr><td>第 {k} 格</td><td>{v}</td></tr>" for k, v in enumerate(values))
    t = visit(drawn("review", f"""<h2>核对</h2><table>{cells}</table><p>门牌: "7 号"</p><table><tr><td>Unit 2: "rear"</td><td><button><img alt="" width=20 height=20></button></td></tr></table>
<script>document.querySelector('h1').textContent = 'Step 2: "Review" it'</script>"""))
    lines = t.state["text"].split("\n")
    assert [x for x in values if x not in lines] == [] and '门牌: "7 号"' in lines, lines
    assert t.state["page"] == 'Step 2: "Review" it' and not re.search(r"^\s*- '", t.shown, re.M), t.shown
    assert '旁边写着「Unit 2: "rear"」' in t.shown, t.shown
    bad, found = t.do("find", {"text": 'call "Ann" first'})
    assert not bad and "Ann" in found and "没有" not in found.split("\n")[0], found


@pytest.mark.parametrize("now,lands", [("1003, 1001, 1002", True), ("1002, 1003", False)], ids=["上面多了一行", "那一行没有了"])
def test_the_list_was_drawn_again(visit, now: str, lands: bool) -> None:
    """模型看过以后列表重画了：几行里都有「取消」，照那一行的字认，点的还是订单 1001；那一行没有了的，不点到别的订单上。"""
    t = visit(drawn("again", LATER.format("1001, 1002", now)))
    args = t.gate("click", {"ref": t.ref('button "取消')}, kind="delete")
    time.sleep(3)
    bad, text = t.call("click", args)
    assert bad is not lands and ("点到了 订单 1001" in t.do("look")[1]) is lands and (lands or "点到了" not in t.shown), text


def test_another_order_with_the_same_button(visit) -> None:
    """同一个按钮，页名从「订单 7」变成「订单 8」：要删的先提醒一次，看过了再来就按；只是看的不拦。"""
    for kind, tries in (("delete", 2), (None, 1)):
        t = visit(drawn("order", f"<script>const h = document.querySelector('h1'); h.textContent = '订单 7'; setTimeout(() => {{ h.textContent = '订单 8' }}, 2500)</script><button {NOTE}>删除</button><p id=note>没点</p>"))
        args = t.gate("click", {"ref": t.ref('button "删除')}, kind=kind)
        time.sleep(3)
        bad, text = t.call("click", args)
        assert bad is (tries == 2) and (not bad or "这一页的名字原来是「订单 7」，现在是「订单 8」" in text), text
        assert not bad or t.do("click", {"ref": t.ref('button "删除')}, kind=kind)[0] is False
        assert "点到了" in t.do("look")[1]
