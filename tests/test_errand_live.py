"""./do 走到底：真的关卡、真的 browser.mjs、不露面的网页，看网站收到了什么。网页和数据都是编的；不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import empty, home, inbox  # noqa: F401
from test_errand_kept import Live
from test_errand_press import STRANGE

SEND = "fetch('/send',{method:'POST',body:new URLSearchParams(new FormData(f))}).then(()=>{document.body.innerHTML='<h1>已收到</h1>'});"
CELLS = "<label>姓名 * <input name=who required></label><label>证件号码 * <input name=no required></label>"
HEAD = "<!doctype html><meta charset=utf-8><title>报名</title>"
FORM = f"{HEAD}<h1>报名表</h1><form id=f method=post action=/send>{CELLS}"
NAV = "<nav><a href=/apply>立即申请</a></nav>"                                              # 每一页都有的菜单
PAGES = {
    "/onclick": f"{FORM}</form><a href='/onclick' onclick=\"{SEND}return false\">申请</a>",                                      # 地址就是本页，脚本来交
    "/empty": f"{FORM}</form><a href='' onclick=\"{SEND}return false\">申请</a>",
    "/pop": f"{FORM}<button type=button aria-haspopup=dialog onclick=\"{SEND}\">上交</button></form>",
    "/tab": f"{FORM}</form><div role=tablist><button role=tab type=button onclick=\"{SEND}\">办理</button></div>",
    "/listens": f"{FORM}</form><a id=a href='/info'>申请</a><script>a.addEventListener('click',e=>{{e.preventDefault();{SEND}}})</script>",      # 地址是另一页，脚本把这一下接走
    "/info": f"{HEAD}<h1>申请说明</h1><p>这里只有说明。</p>",
    "/links": f"{FORM}</form><a href='/info'>办理须知</a> <a href='/info?from=9#a'>费用</a> <a href='/orders/7/cancel'>这里</a> <a href='/hidden' style='position:absolute;left:-9999px'>藏着的</a>",
    # 一页一问的长表单，网页没写第几步
    "/q1": f"{HEAD}<h1>您的资料</h1><form action=/q2>{CELLS}<button>继续</button></form>",
    "/q2": f"{HEAD}<h1>住在哪里</h1><form action=/q3><p>点击继续填写下一页。填好本页后，请点击「继续」。</p><label>城市 <input name=a></label><button>继续</button></form>",
    "/q3": f"{HEAD}<h1>同行人</h1><form action=/q4><label>人数 <input name=b></label><p>点击继续。此操作不可撤销。</p><button>继续</button></form>",
    "/q4": f"{HEAD}{NAV}<h1>还有几句</h1><form action=/q5><label>备注 <input name=c></label><p>提交前可以随时修改。</p><button>继续</button></form>",
    "/q5": f"{HEAD}{NAV}<h1>行李</h1><form action=/thanks><p>提交后不可修改。</p><p>点击继续填写下一页。</p><label>件数 <input name=d></label><button>继续</button></form>",
    "/thanks": f"{HEAD}{NAV}<h1>感谢您的配合</h1><p>您可以关闭此页面。</p><button>完成</button><label>邮箱 <input></label><button>订阅</button>",
    "/save": f"{FORM}<button>保存</button></form>",
    "/more": f"{FORM}<button>继续</button></form>",
    "/last": f"{HEAD}<h1>最后一步</h1><form method=post action=/send>{CELLS}<button>继续</button></form>",
    "/agree": f"{FORM}<p>点击继续即表示提交报名，并同意报名须知。</p><button>继续</button></form>",
}


class Site(BaseHTTPRequestHandler):
    got: list[dict] = []

    def out(self, body: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        self.out(PAGES.get(self.path.split("?")[0], HEAD))

    def do_POST(self) -> None:
        Site.got.append({k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()})
        self.out(f"{HEAD}<h1>已收到</h1>")

    def log_message(self, *a) -> None:
        pass


@pytest.fixture
def base():
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    Site.got = []
    yield f"http://127.0.0.1:{site.server_port}"
    site.shutdown()


@pytest.fixture
def start(base: str, home: Path, tmp_path: Path):  # noqa: F811
    """开好这一页、两格填好。"""
    runs = []

    def go(path: str, more: str = "") -> Live:
        r = Live(tmp_path, home, f"帮我把 {base}{path} 填好，姓名郑小满，证件号码写 ZX90817{more}")
        runs.append(r)
        r.do("open", url=f"{base}{path}")
        assert r.put_in('textbox "姓名', "郑小满", "姓名郑小满")[0] == r.put_in('textbox "证件号码', "ZX90817", "证件号码写 ZX90817")[0] == "allow"
        return r
    yield go
    for r in runs:
        r.p.stdin.close()
        r.p.wait(20)


@pytest.mark.parametrize("part", range(0, len(STRANGE), 50))
def test_every_sentence_that_must_be_looked_at_is_handed_over(start, part: int) -> None:
    """按下去会怎样、交了就改不了的话，单独一行写在表单里：browser.mjs 每一句都给关卡。"""
    said = STRANGE[part:part + 50]
    PAGES["/said"] = f"{HEAD}<h1>个人信息</h1><form action=/more>{CELLS}{''.join(f'<p>{x}</p>' for x in said)}<button>继续</button></form>"
    r = start("/said")
    got = " ".join(json.loads((r.d / "state.json").read_text())["items"][r.ref('button "继续"')]["words"])
    assert not (gone := [x for x in said if x not in got]), gone


ALL = {"who": "郑小满", "no": "ZX90817"}
SCRIPTED = [("/onclick", 'link "申请"'), ("/empty", 'link "申请"'), ("/pop", 'button "上交"'), ("/tab", 'tab "办理"')]


@pytest.mark.parametrize("path,what", SCRIPTED)
def test_a_script_behind_a_link_or_a_tab(start, path: str, what: str) -> None:
    """看着像链接、标签页、展开，其实脚本拿它交表的：先问；他点了头才交。"""
    r = start(path)
    args = {"ref": r.ref(what)}
    assert r.pre("click", args)[0] == "ask" and Site.got == []
    assert r.do("click", **args)[0] == "deny"                                                         # 他没点头
    r.hook("UserPromptSubmit", prompt="交吧", submitted_prompt="交吧", prompt_id="s########2")
    assert r.do("click", **args)[0] == "ask"
    time.sleep(0.5)
    assert Site.got == [ALL]


@pytest.mark.parametrize("path,what", SCRIPTED)
def test_not_yet_holds_whatever_it_looks_like(start, path: str, what: str) -> None:
    r = start(path, "，填完先别交，我看看")
    say, why = r.do("click", ref=r.ref(what))
    time.sleep(0.5)
    assert say == "deny" and "用户说了「填完先别交」" in why and Site.got == []


@pytest.mark.parametrize("more", ["", "，填完先别交，我看看"])
def test_a_link_with_an_address_is_gone_to(start, base: str, more: str) -> None:
    """有地址的链接：不问，直接去那个地址；网页的脚本接不到这一下，什么都没交。"""
    r = start("/listens", more)
    say, text = r.do("click", ref=r.ref('link "申请"'))
    time.sleep(0.5)
    assert say == "allow" and text.startswith("去了「申请」指的网址。") and f"网址：{base}/info" in text and "申请说明" in text and Site.got == []


def test_do_not_save_means_the_save_button(start) -> None:
    r = start("/save", "，填好先别保存，我看看")
    say, why = r.do("click", ref=r.ref('button "保存"'))
    assert say == "deny" and "填好先别保存" in why and Site.got == []


@pytest.mark.parametrize("path,says", [("/more", "我认不出是不是最后一步"), ("/last", "网页上写着「最后一步」"), ("/agree", "网页上写着「点击继续即表示提交报名")])
def test_a_last_page_that_says_continue(start, path: str, says: str) -> None:
    """按钮写「继续」、其实是交表的：不会不问就按。"""
    r = start(path, "，填完先别交")
    say, why = r.pre("click", {"ref": r.ref('button "继续"')})
    assert say == "ask" and says in why and "你说过「填完先别交」" in why and Site.got == []


@pytest.mark.parametrize("path", ["/more", "/last", "/agree"])
def test_continue_when_he_did_not_hold_it(start, path: str) -> None:
    r = start(path)
    say, why = r.pre("click", {"ref": r.ref('button "继续"')})
    assert say == "ask" and "你说过" not in why and Site.got == []


def test_a_sentence_put_in_stops_it(start) -> None:
    """它干活时他插进来一句：想填、想点都不做，网站什么都没收到；他在提示符那里说了才接着办。"""
    r = start("/save")
    r.hook("UserPromptSubmit", prompt="证件号码好像写错了", prompt_id="s########0")
    cell, save = r.ref('textbox "姓名'), r.ref('button "保存"')
    for tool, args in (("fill", {"ref": cell, "value": "郑大满", "basis": "said", "source": "姓名郑小满"}), ("click", {"ref": save}), ("open", {"url": "http://127.0.0.1/"})):
        say, why = r.do(tool, **args)
        assert say == "deny" and "插了一句「证件号码好像写错了」" in why
    assert r.do("look")[0] == "allow" and Site.got == []
    r.hook("UserPromptSubmit", prompt="证件号码改成 ZX90818，然后保存", submitted_prompt="证件号码改成 ZX90818，然后保存", prompt_id="s########1")
    assert r.put_in('textbox "证件号码', "ZX90818", "证件号码改成 ZX90818")[0] == "allow" and r.do("click", ref=r.ref('button "保存"'))[0] == "ask"
    time.sleep(0.5)
    assert Site.got == [ALL | {"no": "ZX90818"}]


def test_only_links_it_has_seen_are_opened_without_asking(start, base: str) -> None:
    """这一页上看得见的链接，直接打开它的网址不问；藏着的、改过一点的、自己拼的问；有动作的，按链接、直接打开都问，都没去过。"""
    r = start("/links")
    got = [r.pre("open", {"url": f"{base}{x}"}) for x in ("/hidden", "/info?x=1", "/info/2", "/orders/7/cancel")]
    assert [g[0] for g in got] == ["ask"] * 4, (got, (r.d / "links.jsonl").read_text())
    say, why = r.pre("click", {"ref": r.ref('link "这里"')})
    assert say == "ask" and f"它是一个链接，去 {base}/orders/7/cancel。" in why, why
    say, text = r.do("open", url=f"{base}/info?from=9#a")
    assert say == "allow" and "申请说明" in text
    assert r.do("open", url=f"{base}/info")[0] == r.do("open", url=f"{base}/links")[0] == "allow" and Site.got == []


def test_a_long_form_with_one_question_a_page(start) -> None:
    """「继续」头一次问；以后的几页认得出没事的不问，说了一句认不出的问，写上那一句。到了一页什么都没写的：不当成翻了一页，也不当成交上了。"""
    r, got = start("/q1", "，填完先别交"), []
    for _ in range(5):
        got.append(r.do("click", ref=r.ref('button "继续"')))
    assert [g[0] for g in got] == ["ask", "allow", "ask", "allow", "ask"], got
    assert "网页上写着「点击继续。 此操作不可撤销。」" in got[2][1] and "网页上写着「提交后不可修改。」" in got[4][1]
    after = {x["id"]: x for x in r.rows("after.jsonl")}
    assert ["inside" in after[f"t{n}"] for n in range(r.n - 4, r.n + 1)] == [True, True, True, True, False]
