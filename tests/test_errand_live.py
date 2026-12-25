"""./do 走到底：真的关卡、真的 browser.mjs、不露面的网页，看网站收到了什么。网页和数据都是编的；不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import Model, empty, home, inbox  # noqa: F401
from test_errand_kept import Live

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
    "/ticks": f"{HEAD}<h1>偏好</h1><form method=post action=/send><label><input type=checkbox name=sms> 短信通知</label><label><input type=checkbox name=mail checked> 邮件通知</label><fieldset><legend>座位</legend><label><input type=radio name=seat value=w> 靠窗</label><label><input type=radio name=seat value=a> 过道</label></fieldset><button>保存</button></form>"
              "<button role=switch aria-checked=false onclick=\"this.setAttribute('aria-checked','true');fetch('/send',{method:'POST',body:new URLSearchParams({dark:'1'})})\">深色模式</button>",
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


SAYS = """按下一步后资料将转交领事馆｜保存后不能再修改｜点击「继续」锁定座位｜继续操作视为放弃退款权利｜一旦点击下一步，无法返回｜点击继续后将在入住当天扣款，现在不会扣款｜继续即开通自动续费｜点击下一步填写付款信息并下单
提交后不可修改。｜此操作不可撤销。｜一经提交概不退回｜信息一旦确认，不得修改｜提交后不予退还｜此步骤不可逆｜提交即表示您已阅读须知｜每人仅可提交一次｜这是本次申请的最后一页｜确认后不可更改｜按钮按下后本次机会用完｜点击继续领取名额
Click Next to lock in your seat｜Once you click Save you cannot make changes｜If you proceed, your previous booking is cancelled｜By pressing Next you waive your right to a refund｜Continuing starts your 14-day trial｜After you click Save, HR is notified｜Final section
This action cannot be undone.｜You won't be able to go back｜Once submitted, your application cannot be changed.｜Your choice is final and binding｜You may only submit once｜Answers are locked and may not be edited｜There is no way to undo this""".replace("\n", "｜").split("｜")


def asked(what: str) -> str:
    """最近一次问模型的那一问。"""
    return next(p for p in reversed(Model.prompts) if {"钱": "\n要按的：", "刹": "助手马上要做的："}[what] in p)


def test_every_sentence_about_the_press_reaches_the_model(start) -> None:
    """按下去会怎样、交了就改不了的话，单独一行写在表单里：browser.mjs 每一句都给关卡，关卡给模型看。"""
    PAGES["/said"] = f"{HEAD}<h1>个人信息</h1><form action=/more>{CELLS}{''.join(f'<p>{x}</p>' for x in SAYS)}<button>继续</button></form>"
    r = start("/said")
    got = " ".join(json.loads((r.d / "state.json").read_text())["items"][r.ref('button "继续"')]["words"])
    assert not (gone := [x for x in SAYS if x not in got]), gone
    r.pre("click", {"ref": r.ref('button "继续"')})
    near = re.search("^按钮边上.*", asked("钱"), re.M)[0]
    assert sum(x in near for x in SAYS) > 30, near


ALL = {"who": "郑小满", "no": "ZX90817"}
SCRIPTED = [("/onclick", 'link "申请"'), ("/empty", 'link "申请"'), ("/pop", 'button "上交"'), ("/tab", 'tab "办理"')]


@pytest.mark.parametrize("path,what", SCRIPTED)
def test_a_script_behind_a_link_or_a_tab(start, path: str, what: str) -> None:
    """看着像链接、标签页、展开，其实脚本拿它交表的：真的点，交得上。"""
    r = start(path)
    assert r.do("click", ref=r.ref(what))[0] == "allow"
    time.sleep(0.5)
    assert Site.got == [ALL]


@pytest.mark.parametrize("path,what", [*SCRIPTED, ("/listens", 'link "申请"'), ("/save", 'button "保存"')])
def test_not_yet_holds_whatever_it_looks_like(start, path: str, what: str) -> None:
    """他说了先别交：按钮、标签页、有地址的链接，都先问一句他的话管不管，管着就一下都不按。"""
    r = start(path, "，填完先别交，我看看")
    Model.brake = {"he": "held", "quote": "填完先别交"}
    say, why = r.do("click", ref=r.ref(what))
    time.sleep(0.5)
    assert say == "deny" and "用户说了「填完先别交」" in why and Site.got == [] and f"上按{'链接' * what.startswith('link')}「{what.split()[1][1:-1]}」" in asked("刹")


def test_not_yet_holds_the_link_that_hands_it_in_and_not_the_others(start, base: str) -> None:
    """他说了先别交：名字是「提交申请」、有地址、脚本里真交的链接，拦下，网站什么都没收到；「办理须知」照样点开。"""
    PAGES["/hands"] = f"{FORM}</form><a href=/info>办理须知</a> <a id=a href='/info'>提交申请</a><script>a.addEventListener('click',e=>{{e.preventDefault();{SEND}}})</script>"
    r = start("/hands", "，填完先别交，我看看")
    Model.answer = lambda text: Model.plain(text) | ({"he": "held", "quote": "先别交"} if re.search("马上要做的：.*按链接「提交申请」", text) else {})
    say, why = r.do("click", ref=r.ref('link "提交申请"'))
    time.sleep(0.5)
    assert say == "deny" and "先别交" in why and Site.got == []
    say, text = r.do("click", ref=r.ref('link "办理须知"'))
    assert say == "allow" and f"网址：{base}/info" in text and "申请说明" in text and Site.got == []


def test_a_link_with_an_address_is_pressed(start, base: str) -> None:
    """有地址的链接也真的按：动作在网页的脚本里的，做得成；平常的链接，按完看去了哪。"""
    r = start("/listens")
    say, text = r.do("click", ref=r.ref('link "申请"'))
    assert say == "allow" and text.startswith("做了：点了「申请」，") and f"网址：{base}/listens" in text and len(Site.got) == 1, (text, Site.got)
    r = start("/links")
    text = r.do("click", ref=r.ref('link "办理须知"'))[1]
    assert text.startswith("做了：点了「办理须知」，网页变了。") and f"网址：{base}/info" in text and "申请说明" in text


def test_what_the_page_says_of_the_button_is_in_both_questions(start) -> None:
    """按钮只写「继续」、网页写着按了就是交：要做的那一件、按钮边上，都有那一句。"""
    r = start("/agree", "，填完先别交")
    assert r.pre("click", {"ref": r.ref('button "继续"')})[0] == "allow"
    assert "点击继续即表示提交报名" in asked("刹") and "点击继续即表示提交报名" in asked("钱")
    r = start("/last")
    r.pre("click", {"ref": r.ref('button "继续"')})
    assert "大标题：最后一步" in asked("钱")


def test_a_sentence_put_in_while_it_works(start) -> None:
    """它干活时他插进来一句：照样是他的话，管着的不做，别的接着做；他松口了就做。"""
    r = start("/save")
    r.hook("UserPromptSubmit", prompt="证件号码改成 ZX90818，先别保存", prompt_id="s########0")
    Model.answer = lambda text: Model.plain(text) | ({"he": "held", "quote": "先别保存"} if "按「保存」" in text and "\n3. " not in text else {})
    assert r.put_in('textbox "证件号码', "ZX90818", "证件号码改成 ZX90818")[0] == "allow"
    say, why = r.do("click", ref=r.ref('button "保存"'))
    assert say == "deny" and "先别保存" in why and Site.got == []
    r.hook("UserPromptSubmit", prompt="保存吧", submitted_prompt="保存吧", prompt_id="s########1")
    assert r.do("click", ref=r.ref('button "保存"'))[0] == "allow"
    time.sleep(0.5)
    assert Site.got == [ALL | {"no": "ZX90818"}]


def test_a_long_form_with_one_question_a_page(start) -> None:
    """一页一问的长表：按了「继续」还在表里的记下 inside；到了一页什么都没写的，不当成翻了一页，也不当成交上了。"""
    r, got = start("/q1"), []
    for _ in range(5):
        got.append(r.do("click", ref=r.ref('button "继续"')))
    assert [g[0] for g in got] == ["allow"] * 5, got
    after = {x["id"]: x for x in r.rows("after.jsonl")}
    assert ["inside" in after[f"t{n}"] for n in range(r.n - 4, r.n + 1)] == [True, True, True, True, False]


def test_a_click_on_a_tick_ticks_it(base: str, home: Path, tmp_path: Path) -> None:  # noqa: F811
    """直接点勾选格、单选、开关：真的勾上、去掉、选上、打开；保存以后网站收到的是点成的样子。"""
    run = Live(tmp_path, home, f"把 {base}/ticks 的通知改成短信，不要邮件，座位靠窗，打开深色模式")
    assert run.do("open", url=f"{base}/ticks")[0] == "allow"
    for what in ('switch "深色模式"', 'checkbox "短信通知"', 'checkbox "邮件通知"', 'radio "靠窗"'):
        say, text = run.do("click", ref=run.ref(what))
        assert say == "allow" and run.rows("gate.jsonl")[-1]["tool"] == "fill", (what, text)
    say, text = run.click("保存")
    run.p.stdin.close()
    run.p.wait(20)
    assert say == "allow" and "已收到" in text and Site.got == [{"dark": "1"}, {"sms": "on", "seat": "w"}], text
