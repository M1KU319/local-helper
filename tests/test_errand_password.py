"""./do 填密码（errand/secret.mjs，工具 password）：值从哪来、存到哪、有没有漏出去。
钥匙串、弹框是假的（security、osascript 换成小脚本，接在 ERRAND_BIN 上），另有一项用真的 security 写一个临时的钥匙串文件；网页是编的，浏览器是不露面的 WKWebView。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import ERRAND, NODE, home  # noqa: F401
from test_errand_browser import Tool

SECURITY = '''#!{python}
import json, sys, shlex, pathlib
d = pathlib.Path({d!r}); f = d / "keys.json"
if (d / "broken").exists(): sys.exit(36)
keys = json.loads(f.read_text()) if f.exists() else {{}}
with (d / "calls").open("a") as c: c.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
if sys.argv[1] == "-i":
    a = shlex.split(sys.stdin.read())
    assert a[0] == "add-generic-password" and a[1:4] == ["-U", "-s", "local-helper-login"] and a[4] == "-a" and a[6] == "-w"
    keys[a[5]] = a[7]; f.write_text(json.dumps(keys))
elif sys.argv[1] == "dump-keychain":
    assert sys.argv[2:] == []
    print('keychain: "/x"\\nclass: "genp"\\nattributes:\\n    "acct"<blob>="别人的"\\n    "svce"<blob>="Chrome Safe Storage"')
    for k in keys: print('keychain: "/x"\\nclass: "genp"\\nattributes:\\n    0x00000007 <blob>="local-helper-login"\\n    "acct"<blob>=' + ('"' + k.replace("\\\\", "\\\\134") + '"' if k.isascii() else "0x" + k.encode().hex().upper() + '  "..."') + '\\n    "svce"<blob>="local-helper-login"')
else:
    key = sys.argv[sys.argv.index("-a") + 1]
    if key not in keys: sys.exit(44)
    if sys.argv[1] == "delete-generic-password": del keys[key]; f.write_text(json.dumps(keys))
    else: print(keys[key])
'''
OSASCRIPT = '''#!{python}
import json, sys, pathlib
d = pathlib.Path({d!r}); a = d / "answers.json"
with (d / "boxes").open("a") as c: c.write(json.dumps(sys.argv[-1], ensure_ascii=False) + "\\n")
left = json.loads(a.read_text()) if a.exists() else []
if not left: sys.exit(1)
a.write_text(json.dumps(left[1:])); print(left[0])
'''


class Fakes:
    """假的 security 和 osascript，放在 bin 里。keys：现在钥匙串里的。"""

    def __init__(self, d: Path) -> None:
        self.d, self.bin = d, d / "bin"
        self.bin.mkdir(parents=True)
        for name, text in (("security", SECURITY), ("osascript", OSASCRIPT)):
            (self.bin / name).write_text(text.format(python=sys.executable, d=str(d)))
            (self.bin / name).chmod(0o755)

    def keep(self, key: str, value: str) -> None:
        (self.d / "keys.json").write_text(json.dumps(self.raw() | {key: value.encode().hex()}))

    def raw(self) -> dict:
        return json.loads((self.d / "keys.json").read_text()) if (self.d / "keys.json").exists() else {}

    def keys(self) -> dict[str, str]:
        return {k: bytes.fromhex(v).decode() for k, v in self.raw().items()}

    def answers(self, *said: str) -> None:
        """他在弹框里依次怎么答：密码；None 是按了取消，… 是没理。"""
        (self.d / "answers.json").write_text(json.dumps([{None: "cancel", ...: "late"}.get(x, f"ok{x}") for x in said]))

    def boxes(self) -> list[str]:
        return [json.loads(x) for x in (self.d / "boxes").read_text().split("\n") if x] if (self.d / "boxes").exists() else []

    def calls(self) -> str:
        return (self.d / "calls").read_text() if (self.d / "calls").exists() else ""

    def broken(self) -> None:
        (self.d / "broken").touch()


@pytest.fixture
def fakes(tmp_path: Path) -> Fakes:
    return Fakes(tmp_path / "fakes")


LOGIN = """<!doctype html><meta charset=utf-8><title>登录</title><h1>登录</h1><form method=post action=/in><label>邮箱 <input name=mail value=lu@example.com></label><label>密码 <input type=password name=pw %s></label><button>登录</button></form>"""
CHANGE = """<!doctype html><meta charset=utf-8><title>改密码</title><h1>改密码</h1><form method=post action=/in><label>现在的密码 <input type=password name=old></label><label>新密码 <input type=password name=new %s></label><label>再输一遍 <input type=password name=again></label><button>保存</button></form>"""


class Site(BaseHTTPRequestHandler):
    """编的网站。got 是交上来的表；on 是交到哪个网址回哪一页（字，或者照交来的表算）；tabs 是浏览器依次说现在开着哪几个标签页，最后一次的一直用（替身只有一张网页，几个标签页看的都是它）。"""
    got: list[dict] = []
    pages: dict[str, str] = {}
    on: dict = {}
    tabs: list[list[str]] = []

    def do_GET(self) -> None:
        self.reply(Site.pages[self.path])

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path.startswith("/stub/"):
            return self.reply(json.dumps({"tabs": Site.tabs.pop(0) if len(Site.tabs) > 1 else Site.tabs[0]} if self.path == "/stub/tabs.list" else {}))
        Site.got.append({k: v[0] for k, v in parse_qs(body).items()})
        there = Site.on.get(self.path, LOGIN.replace("<h1>登录</h1>", "<h1>登录</h1><p>密码不对</p>"))
        self.reply(there if isinstance(there, str) else there(Site.got[-1]))

    def reply(self, body: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a) -> None:
        pass


@pytest.fixture
def login(home: Path, tmp_path: Path, fakes: Fakes, monkeypatch):  # noqa: F811
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ERRAND_STUB", f"http://127.0.0.1:{server.server_port}/stub")
    Site.got, Site.on, Site.tabs, Site.pages = [], {}, [["t1"]], {"/": LOGIN.replace("%s", ""), "/short": LOGIN.replace("%s", "oninput='value = value.slice(0, 4)'"), "/change": CHANGE.replace("%s", ""), "/sixteen": CHANGE.replace("%s", "maxlength=16")}
    (tmp_path / "run").mkdir()
    t = Tool(tmp_path / "run", home, ERRAND_BIN=str(fakes.bin))
    t.origin = f"http://127.0.0.1:{server.server_port}"
    assert t.do("open", {"url": t.origin + "/"})[0] is False
    yield t
    t.close()
    server.shutdown()


def put(t: Tool, what: str = "密码", account: str = "lu@example.com", named: bool = False, **more) -> tuple[bool, str]:
    return t.do("password", {"ref": t.ref(f'textbox "{what}'), "account": account, **more}, named=named)


def clean(t: Tool, fakes: Fakes, *values: str) -> None:
    """这几个密码在这一次的文件夹里、最近看到的页面里、别的程序的参数里都没有。"""
    text = "".join(f.read_text() for f in t.d.iterdir() if f.is_file()) + t.shown + t.do("look")[1] + fakes.calls() + "".join(fakes.boxes())
    for v in values:
        assert v not in text and v.encode().hex() not in text


def test_a_password_kept_in_the_keychain(login: Tool, fakes: Fakes) -> None:
    """存过的直接填，不弹框；登录交上去的真是它；值哪儿都没漏。"""
    fakes.keep(f"{login.origin}|lu@example.com", 'Tr"0\\ub 密&dor')
    bad, text = put(login)
    assert not bad and text.startswith("做了：钥匙串里存着的密码，已经填好。") and fakes.boxes() == [], text
    assert login.did() == {"pass": f"p{login.n}", "origin": login.origin, "account": "lu@example.com", "from": "keychain"} and login.marks() == {"t", "hand"}
    cell = next(i for i in login.state["items"].values() if i["type"] == "password")
    assert cell["value"] == "（已填）" and cell["secret"] == "密码" and login.state["filled"] == []
    login.click('button "登录')
    assert Site.got == [{"mail": "lu@example.com", "pw": 'Tr"0\\ub 密&dor'}]
    clean(login, fakes, 'Tr"0\\ub 密&dor')


def test_asking_him_once(login: Tool, fakes: Fakes) -> None:
    """哪儿都没有：弹框问，框里写着哪个网站、哪个账号；存进钥匙串，下一次不再问。第二次来就是不对，再问一次换掉；第三次不试了。"""
    fakes.answers("第一个-1", "第二个-2", "第三个-3")
    bad, text = put(login)
    assert not bad and "弹出的框里输的密码" in text and fakes.keys() == {f"{login.origin}|lu@example.com": "第一个-1"} and login.origin in fakes.boxes()[0] and "lu@example.com" in fakes.boxes()[0]
    assert "密码不对" in login.click('button "登录')[1]
    bad, text = put(login)
    assert not bad and "刚才填的密码没登上" in fakes.boxes()[1] and fakes.keys() == {f"{login.origin}|lu@example.com": "第二个-2"}
    login.click('button "登录')
    bad, text = put(login)
    assert bad and text.startswith("没做：") and "不再试" in text and len(fakes.boxes()) == 2 and login.marks() == {"t"}
    assert [x["pw"] for x in Site.got] == ["第一个-1", "第二个-2"]
    clean(login, fakes, "第一个-1", "第二个-2")


@pytest.mark.parametrize("said,why", [(None, "按了取消"), (..., "10 分钟没人理"), ("", "什么都没输")])
def test_he_does_not_answer(login: Tool, fakes: Fakes, said, why: str) -> None:
    fakes.answers(said)
    bad, text = put(login)
    assert bad and text.startswith("没做：") and why in text and fakes.keys() == {} and login.marks() == {"t"}, text


def test_a_password_he_typed_in_the_chat(login: Tool, fakes: Fakes) -> None:
    """他在对话里打的：只给他点过名的网站；没点过名的弹框。用过一次就不再拿去别处；一句里有两个的分不清，弹框。"""
    (login.d / "secrets.json").write_text(json.dumps([{"value": "早先说的-0", "t_ms": 1}, {"value": "对话里的-1", "t_ms": 5}]))
    fakes.answers("框里的-2", "框里的-3")
    assert "弹出的框里输的密码" in put(login)[1]                      # 这个网站他没点过名
    bad, text = put(login, account="other", named=True)
    assert not bad and "用户在对话里说的密码" in text and fakes.keys()[f"{login.origin}|other"] == "对话里的-1" and login.did()["from"] == "typed"
    (login.d / "secrets.json").write_text(json.dumps([{"value": "甲-1", "t_ms": 9}, {"value": "乙-2", "t_ms": 9}]))
    assert "弹出的框里输的密码" in put(login, account="third", named=True)[1] and len(fakes.boxes()) == 2


def test_a_new_password(login: Tool, fakes: Fakes) -> None:
    """改密码：旧的照存着的填，新的程序生成、先存好再填，再输一遍的那格是同一个；旧的另留一份。"""
    fakes.keep(key := f"{login.origin}|lu@example.com", "旧密码-000")
    login.do("open", {"url": login.origin + "/change"})
    assert "钥匙串里存着的" in put(login, "现在的密码")[1]
    bad, text = put(login, "新密码", make=True)
    assert not bad and "生成了一个新的强密码" in text and login.did()["from"] == "new", text
    assert not put(login, "再输一遍", make=True)[0]
    new = fakes.keys()[key]
    assert len(new) == 20 and re.search("[a-z]", new) and re.search("[A-Z]", new) and re.search(r"\d", new) and fakes.keys()[f"{key}|旧"] == "旧密码-000"
    login.click('button "保存')
    assert Site.got == [{"old": "旧密码-000", "new": new, "again": new}] and fakes.boxes() == []
    clean(login, fakes, new, "旧密码-000")


def test_a_password_that_is_only_a_few_numbers(login: Tool, fakes: Fakes) -> None:
    """密码是几个数的：单独出现的抹掉，编号、别的数里碰巧有它的不切坏，留给关卡的那一份还读得了。"""
    Site.pages["/pin"] = LOGIN.replace("%s", "") + "<p>验证 1234 通过</p><p>单号 AB12345</p><button>1234</button>"
    fakes.keep(f"{login.origin}|lu@example.com", "1234")
    login.do("open", {"url": login.origin + "/pin"})
    assert not put(login)[0]
    bad, text = login.do("look")
    assert "验证 〔密码〕 通过" in text and "单号 AB12345" in text and login.state["at"] > 1e12
    assert not login.click("button \"〔密码〕")[0]                     # 自己的字里有它的，照样点得了


def test_the_old_one_after_the_new_one(login: Tool, fakes: Fakes) -> None:
    """先填了新的、再填旧的：旧的那一格填的还是旧的。格子最多收 16 位的，生成的就是 16 位。"""
    fakes.keep(key := f"{login.origin}|lu@example.com", "旧密码-000")
    login.do("open", {"url": login.origin + "/sixteen"})
    assert not put(login, "新密码", make=True)[0] and not put(login, "现在的密码")[0] and not put(login, "再输一遍", make=True)[0]
    login.click('button "保存')
    assert Site.got[0]["old"] == "旧密码-000" and Site.got[0]["new"] == Site.got[0]["again"] == fakes.keys()[key] and len(Site.got[0]["new"]) == 16


def test_a_password_that_does_not_go_in(login: Tool, fakes: Fakes) -> None:
    """格子只收 4 位：没填进去就说没填进去，不带值；新生成的不留在钥匙串里。"""
    login.do("open", {"url": login.origin + "/short"})
    fakes.keep(key := f"{login.origin}|lu@example.com", "很长的密码-12345")
    for more in ({}, {"make": True}):
        bad, text = put(login, **more)
        assert bad and "密码没填进去" in text and fakes.keys()[key] == "很长的密码-12345", text
    clean(login, fakes, "很长的密码-12345")


CELLS = {      # 一格的写法：state 里的 secret，password 收不收，fill 收不收
    "找回密码页的邮箱": ("<fieldset><legend>找回密码</legend><label>这一格 <input name=mail></label></fieldset>", None, True, True), "name 里写着密码": ("<label>这一格 <input name=password_reset_email></label>", None, True, True),
    "邮箱格": ("<label>这一格 <input type=email name='forgot_password[email]'></label>", None, False, True), "账号密码登录的账号": ("<fieldset><legend>账号密码登录</legend><label>这一格 <input name=u></label><label>密码 <input type=password></label></fieldset>", None, True, True),
    "盖成圆点的": ("<label>这一格 <input style='-webkit-text-security:disc' value=Mango8></label>", "密码", True, False), "autocomplete 写着的": ("<label>这一格 <input autocomplete='section-a new-password'></label>", "密码", True, False), "真的密码格": ("<label>这一格 <input type=password></label>", "密码", True, False),
    "路由器的 Wi-Fi 密码": ("<label>这一格（Wi-Fi 密码） <input value=Mango8></label>", "像密码", True, True), "点了显示密码": ("<label>这一格 <input id=x type=password value=Mango8></label><script>setTimeout(() => { x.type = 'text' }, 1000)</script>", "像密码", True, True),
    "邮编": ("<label>这一格 PIN code（邮政编码） <input value=560001></label>", None, False, True), "密码提示问题": ("<label>这一格 密码提示问题 <input></label>", None, False, True), "验证码": ("<label>这一格 验证码 <input name=pin></label>", "验证码", False, True),
}


@pytest.mark.parametrize("name", CELLS)
def test_what_counts_as_a_password(login: Tool, fakes: Fakes, name: str) -> None:
    """真的密码格只用 password 填；名字里写着密码的平常格子两样都收，值照样盖着；标题、name 里才写着的，是平常的一格。没有哪一格两样都不收。"""
    body, secret, by_password, by_fill = CELLS[name]
    Site.pages["/cell"] = page("办事", f"<form method=post action=/in>{body}<button>好</button></form>")
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    login.do("open", {"url": login.origin + "/cell"})
    time.sleep(1.2)
    login.do("look")
    i = login.state["items"][login.ref('textbox "这一格')]
    assert (i["secret"], i["pass"]) == (secret, by_password) and "Mango8" not in login.shown + json.dumps(login.state) and ("560001" in login.shown) is (name == "邮编"), (i, login.shown)
    bad, text = put(login, "这一格")
    assert bad is not by_password and (by_password or "不是密码格。用 fill" in text), text
    login.do("look")
    bad, text = login.do("fill", {"ref": login.ref('textbox "这一格'), "value": "他说的 8", "basis": "said", "source": "他说的 8"})
    assert bad is not by_fill and (by_fill or "密码格用 password 填" in text), text


@pytest.mark.parametrize("asked", [True, False])
def test_the_price_went_up_before_the_pay_password(login: Tool, fakes: Fakes, asked: bool) -> None:
    """支付密码填够位数就付了：填以前和按付款一样再比一遍价钱。问过他的比框里写的；没问过的（价钱那时候还没出来），多出一句应付就先不填。"""
    Site.pages["/pay"] = page("收银台", """<p id=due>%s</p><label>支付密码 <input type=password maxlength=6 oninput="if (value.length === 6) fetch('/in', { method: 'POST', body: 'due=' + due.textContent })"></label><button onclick="due.textContent = '应付 ¥980'">刷新</button>""" % ("应付 ¥680" if asked else "加载中"))
    fakes.keep(f"{login.origin}|{KEY}", "583920")
    login.do("open", {"url": login.origin + "/pay"})
    given = login.gate("password", {"ref": login.ref('textbox "支付密码'), "account": KEY}, "ask" if asked else "allow", named=True, **{"kind": "pay", "pay": {"line": "应付 ¥680", "amount": "¥680", "payee": ""}} if asked else {})
    login.click('button "刷新')
    bad, text = login.call("password", given)
    assert bad and ("网页上的钱变了：原来「应付 ¥680」「¥680」，现在「应付 ¥980」" if asked else "网页刚多出这一句：「应付 ¥980」") in text and Site.got == [] and login.marks(login.n - 1) == {"t"}, text


def test_only_password_cells(login: Tool, fakes: Fakes) -> None:
    """不是密码格的不填；http 的网站提醒一次，再来就填，说明它不是加密的（本机、家里局域网的不提醒）。"""
    out = login.origin.replace("127.0.0.1", "[::ffff:7f00:1]")
    fakes.keep(f"{out}|lu@example.com", "abc-12345")
    bad, text = put(login, "邮箱")
    assert bad and text.startswith("没做：这一格不是密码格") and login.marks() == {"t"}, text
    assert login.do("open", {"url": out + "/"}, at={"site": "[::ffff:7f00:1]"})[0] is False
    bad, text = put(login)
    assert bad and "不是加密的网页" in text and "再来一次就填" in text and login.marks() == {"t"} and fakes.boxes() == [], text
    bad, text = put(login)
    assert not bad and "这个网站不是加密的，做完告诉用户" in text and login.did() == {"pass": f"p{login.n}", "origin": out, "account": "lu@example.com", "from": "keychain", "plain": True}, text


def test_addresses_at_home() -> None:
    """家里局域网的地址不提醒：整个对得上才算，装成这样的网站不是。"""
    home_, away = ["192.168.1.1", "10.0.0.138", "172.16.0.1", "172.31.9.9", "169.254.3.4", "nas.local", "router", "localhost", "127.0.0.1", "[::1]", "a.localhost"], ["example.com", "192.168.1.1.example.com", "10.example.com", "172.32.0.1", "172.15.0.1", "193.168.1.1", "nas.local.example.com", "[::ffff:7f00:1]", "8.8.8.8"]
    out = subprocess.run([NODE, "--input-type=module", "-e", f"import {{ nearby }} from {json.dumps(str(ERRAND / 'secret.mjs'))}; console.log(JSON.stringify({json.dumps(home_ + away)}.map(nearby)))"], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [True] * len(home_) + [False] * len(away)


def test_what_chrome_filled_in(login: Tool, fakes: Fakes, home: Path) -> None:  # noqa: F811
    """Chrome 自己填好的：点一下那一格让它放出来，只看长度，不读值、不碰钥匙串。点了还是空的，照没有办。替身不会自动填，拿一个改过的 matches 顶替 :autofill。"""
    fakes.keep(f"{login.origin}|lu@example.com", "钥匙串里的-1")
    page = LOGIN.replace("%s", "onclick=\"if ('%s') this.value = '浏览器存的-7'\"") + "<script>const old = Element.prototype.matches; Element.prototype.matches = function (s) { return s === ':autofill' ? this.type === 'password' : old.call(this, s) }</script>"
    for path, there in (("/auto", "1"), ("/none", "")):
        Site.pages[path] = page.replace("%s", there)
        login.do("open", {"url": login.origin + path})
        assert "Chrome 填好的" in login.shown and next(i for i in login.state["items"].values() if i["type"] == "password")["autofilled"] is True
        bad, text = put(login, account=path)
        if there:
            assert not bad and text.startswith("做了：Chrome 存着的密码，已经填好。") and login.did()["from"] == "chrome" and "find-generic-password" not in fakes.calls(), text
        else:
            assert bad and "输密码的框弹不出来" in text, text
    clean(login, fakes, "浏览器存的-7")


def test_the_real_security(home: Path, tmp_path: Path, login: Tool, fakes: Fakes) -> None:  # noqa: F811
    """真的 security：存、取、列、删都对得上（一个临时的钥匙串文件，不进搜索列表，登录钥匙串不碰）。"""
    chain = tmp_path / "try.keychain-db"
    subprocess.run(["/usr/bin/security", "create-keychain", "-p", "x", chain], check=True)
    try:
        (fakes.bin / "security").write_text(f"""#!{sys.executable}
import subprocess, sys
a = sys.argv[1:]
r = subprocess.run(["/usr/bin/security", "-i"], input=sys.stdin.read().rstrip() + ' "{chain}"\\n', text=True) if a == ["-i"] else subprocess.run(["/usr/bin/security", *a, "{chain}"])
sys.exit(r.returncode)
""")
        for account, value in (('lu "x\\y"@example.com', "Plain-9x"), ("陆小满", "密码 '\"\\$&-1")):
            fakes.answers(value)
            assert "弹出的框里输的" in put(login, account=account)[1]
            login.do("open", {"url": login.origin + "/"})
            bad, text = login.do("run", {"command": f"printf %s {json.dumps(value.encode().hex())} | xxd -r -p; echo; exit 0", "why": "试"})
            assert not bad and text.endswith("输出：\n〔密码〕\n"), text
        t = Tool(tmp_path / "again", home, ERRAND_BIN=str(fakes.bin)) if (tmp_path / "again").mkdir() is None else None
        bad, text = t.do("run", {"command": "echo Plain-9x", "why": "试"})      # 换一个进程：列名字、一个一个取出来，认得出
        t.close()
        assert not bad and text.endswith("输出：\n〔密码〕\n"), text
    finally:
        subprocess.run(["/usr/bin/security", "delete-keychain", chain], check=True)


# ───────────── 登上了没有 ─────────────

KEY = "lu@example.com"


def page(title: str, body: str) -> str:
    return f"<!doctype html><meta charset=utf-8><title>{title}</title><h1>{title}</h1>{body}"


HOME = page("我的账户", "<p>你好</p><a href=/sudo>改设置</a> <a href=/>登录</a>")
SUDO = page("再验一遍", "<form method=post action=/ok><label>密码 <input type=password name=pw></label><button>登录</button></form>")
PLAIN = LOGIN.replace("%s", "")                                     # 登录没成，网页什么都不说，还是那张表


def again(t: Tool, **more) -> tuple[bool, str]:
    """填好密码、按登录。"""
    got = put(t, **more)
    if not got[0]:
        t.click('button "登录')
    return got


def test_asked_again_after_it_worked(login: Tool, fakes: Fakes) -> None:
    """登上以后又要一次（改设置前再验一遍、登录过期）：还用原来的，不弹框，不说没登上。同一个账号填满四回就不再填，照实说填过几回。"""
    fakes.answers("他输的-1")
    Site.pages["/sudo"], Site.on = SUDO, {"/in": HOME, "/ok": HOME}
    assert "弹出的框里输的" in again(login)[1] and "我的账户" in login.shown
    for path in ("/sudo", "/", "/sudo"):
        login.do("open", {"url": login.origin + path})
        bad, text = again(login)
        assert not bad and text.startswith("做了：钥匙串里存着的密码"), text
    assert [x["pw"] for x in Site.got] == ["他输的-1"] * 4 and len(fakes.boxes()) == 1
    login.do("open", {"url": login.origin + "/"})
    bad, text = put(login)
    assert bad and text.startswith("没做：") and "填过 4 回" in text and "分不清是登录过期了还是密码不对" in text and "没登上" not in text and login.marks() == {"t"} and len(fakes.boxes()) == 1, text
    fakes.answers("乙-1")
    assert not put(login, account="别的账号")[0]


def test_chrome_fills_it_again(login: Tool, fakes: Fakes) -> None:
    """Chrome 填好的登上了，再要还用 Chrome 的。没登上的，Chrome 的那个不再用：换钥匙串里的，再不行就停。"""
    auto = "<script>const old = Element.prototype.matches; Element.prototype.matches = function (s) { return s === ':autofill' ? this.type === 'password' : old.call(this, s) }</script>"
    Site.pages["/auto"] = LOGIN.replace("%s", "onclick=\"this.value = '浏览器存的-7'\"") + auto
    Site.on = {"/in": HOME}
    for _ in range(2):
        login.do("open", {"url": login.origin + "/auto"})
        assert again(login)[1].startswith("做了：Chrome 存着的密码")
    assert fakes.boxes() == [] and "find-generic-password" not in fakes.calls()
    fakes.keep(f"{login.origin}|other", "钥匙串里的-1")
    Site.on = {"/in": Site.pages["/auto"]}
    login.do("open", {"url": login.origin + "/auto"})
    assert "Chrome 存着的" in again(login, account="other")[1] and "钥匙串里存着的" in again(login, account="other")[1]
    bad, text = put(login, account="other")
    assert bad and "连着填了两回，都没登上（网页还在要密码）" in text and fakes.boxes() == [], text


def test_chrome_filled_in_someone_else(login: Tool, fakes: Fakes) -> None:
    """Chrome 在账号那一格填的是另一个账号：密码也是那个账号的，不当成这个账号的填好了。换了账号以后也不用它的。"""
    Site.pages["/two"] = LOGIN.replace("%s", "onclick=\"this.value = '别人的-7'\"") + "<script>let on = true; document.querySelector('[name=mail]').oninput = () => { on = false }; const old = Element.prototype.matches; Element.prototype.matches = function (s) { return s === ':autofill' ? this.type === 'password' || (on && this.name === 'mail') : old.call(this, s) }</script>"
    fakes.keep(f"{login.origin}|me@example.com", "我的-1")
    login.do("open", {"url": login.origin + "/two"})
    bad, text = put(login, account="me@example.com")
    assert bad and text.startswith("没做：Chrome 在账号那一格填的是「lu@example.com」") and login.marks() == {"t", "hand", "missed"}, text
    login.do("look")
    assert not login.fill('textbox "邮箱', "me@example.com")[0]
    login.do("look")
    assert "钥匙串里存着的" in put(login, account="me@example.com")[1]
    login.click('button "登录')
    assert Site.got == [{"mail": "me@example.com", "pw": "我的-1"}]


def test_the_page_still_asks(login: Tool, fakes: Fakes) -> None:
    """填完还是要密码的页面，网页又没说为什么：弹框照实说；连着两回就停。他在对话里说了新的，可以再来。"""
    fakes.keep(key := f"{login.origin}|{KEY}", "存着的-1")
    fakes.answers("他输的-2")
    Site.on = {"/in": PLAIN}
    assert not again(login)[0] and not again(login)[0]
    assert len(fakes.boxes()) == 1 and "刚才填过一次密码，网页还在要密码，多半不对" in fakes.boxes()[0] and fakes.keys()[key] == "他输的-2"
    bad, text = put(login, named=True)
    assert bad and "连着填了两回，都没登上（网页还在要密码）" in text and len(fakes.boxes()) == 1 and login.marks() == {"t"}, text
    (login.d / "secrets.json").write_text(json.dumps([{"value": "他说的-3", "t_ms": 5}]))
    Site.on = {"/in": HOME}
    assert "用户在对话里说的密码" in again(login, named=True)[1] and [x["pw"] for x in Site.got] == ["存着的-1", "他输的-2", "他说的-3"]


@pytest.mark.parametrize("said,told", [("账号或密码错误，还可以再试 4 次。", True), ("Incorrect username or password.", True), ("The email and password you entered did not match our records.", True), ("您输入的密码有误", True), ("登录失败，请重试", True),
                                       ("出了点问题。", False), ("如果密码错误，请找回密码。", False)])
def test_a_page_that_says_it_was_wrong(login: Tool, fakes: Fakes, said: str, told: bool) -> None:
    """登录没成，跳到一张没有密码格的页面：认得出「密码错误」的算没登上，弹框抄上网页那句；认不出的当登上了，同一个密码最多填四回。"""
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    fakes.answers("他输的-2")
    Site.on = {"/in": page("登录结果", f"<p>{said}</p><a href=/>返回登录</a>")}
    again(login)
    login.click('link "返回登录')
    if told:
        assert "弹出的框里输的" in again(login)[1] and f"刚才填的密码没登上，网页上写着「{said.split('。')[0]}" in fakes.boxes()[0]
        login.click('link "返回登录')
        bad, text = put(login)
        assert bad and "连着填了两回，都没登上（网页上写着「" in text and len(Site.got) == 2, text
    else:
        for _ in range(3):
            again(login)
            login.click('link "返回登录')
        bad, text = put(login)
        assert bad and "填过 4 回" in text and len(Site.got) == 4 and fakes.boxes() == [], text


def test_login_in_two_pages(login: Tool, fakes: Fakes) -> None:
    """先账号、再密码的：登上以后又要，用原来的；没登上、退回到填账号那一页的，算没登上。"""
    one, two = page("登录", "<form method=post action=/one><label>邮箱 <input name=mail></label><button>下一步</button></form>"), page("输入密码", "<form method=post action=/two><label>密码 <input type=password name=pw></label><button>登录</button></form>")
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    fakes.answers("他输的-2")
    Site.pages["/one"], Site.on = one, {"/one": two, "/two": HOME}

    def through() -> str:
        assert not login.fill('textbox "邮箱', KEY)[0]
        login.do("look")
        login.click('button "下一步')
        return again(login)[1]
    for there in (HOME, one):
        Site.on["/two"] = there
        login.do("open", {"url": login.origin + "/one"})
        assert "钥匙串里存着的" in through() and fakes.boxes() == []
    assert "弹出的框里输的" in through() and "刚才填过一次密码，网页还在要密码" in fakes.boxes()[0]


def test_one_page_that_never_changes_its_address(login: Tool, fakes: Fakes) -> None:
    """单页应用：网址不变，格子没了又来，是登上了又要；转一圈又回到原来那张表、说密码错误的，是没登上。"""
    Site.pages["/app"] = page("应用", """<div id=box></div><button onclick="show('')">要密码</button><script>
      let good = true;
      const show = (said) => { box.innerHTML = `<p>${said}</p><label>密码 <input type=password id=pw></label><button onclick=go()>登录</button>`; };
      const go = () => { box.innerHTML = '<p>请稍等</p>'; setTimeout(() => good ? box.innerHTML = '<p>你好</p>' : show('密码错误'), 2500); };
      show('');</script>""")
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    fakes.answers("他输的-2")
    login.do("open", {"url": login.origin + "/app"})
    for _ in range(2):
        assert "钥匙串里存着的" in again(login)[1]
        time.sleep(2.5)
        login.click('button "要密码')
    assert fakes.boxes() == []
    Site.pages["/app"] = Site.pages["/app"].replace("good = true", "good = false")
    login.do("open", {"url": login.origin + "/app"})
    assert "钥匙串里存着的" in again(login)[1]
    time.sleep(2.5)
    login.do("look")
    assert "弹出的框里输的" in put(login)[1] and "网页上写着「密码错误" in fakes.boxes()[0]


def test_a_form_to_change_it_that_comes_back(login: Tool, fakes: Fakes) -> None:
    """登上以后直接到改密码那一页：不说没登上。新密码不合要求、整张表又出来一遍：旧的还是旧的，新的还是那一个，不弹框；说原来的密码不对的才弹。"""
    fakes.keep(key := f"{login.origin}|{KEY}", "旧密码-000")
    fakes.answers("真的旧密码-9")
    form = Site.pages["/change"].replace("action=/in", "action=/save")
    Site.on = {"/in": form, "/save": form.replace("</h1>", "</h1><p>新密码要有符号</p>")}

    def three() -> None:
        assert not put(login, "现在的密码")[0] and not put(login, "新密码", make=True)[0] and not put(login, "再输一遍", make=True)[0]
        login.click('button "保存')
    again(login)
    three()
    Site.on["/save"] = form.replace("</h1>", "</h1><p>原密码错误</p>")
    three()
    new = fakes.keys()[key]
    assert Site.got[1:] == [{"old": "旧密码-000", "new": new, "again": new}] * 2 and fakes.keys()[f"{key}|旧"] == "旧密码-000" and fakes.boxes() == []
    Site.on["/save"] = HOME
    three()
    assert len(fakes.boxes()) == 1 and "网页上写着「原密码错误" in fakes.boxes()[0]
    assert Site.got[-1] == {"old": "真的旧密码-9", "new": new, "again": new} and fakes.keys()[key] == new and fakes.keys()[f"{key}|旧"] == "真的旧密码-9"


def test_the_new_one_first_and_no_old_one(login: Tool, fakes: Fakes) -> None:
    """钥匙串里没有旧的，先填了新的：旧的那一格弹框问，不拿刚生成的去填；存着的还是新的。"""
    fakes.answers("旧的-1")
    login.do("open", {"url": login.origin + "/change"})
    assert not put(login, "新密码", make=True)[0] and "弹出的框里输的" in put(login, "现在的密码")[1] and not put(login, "再输一遍", make=True)[0]
    login.click('button "保存')
    assert Site.got[0]["old"] == "旧的-1" and Site.got[0]["new"] == Site.got[0]["again"] == fakes.keys()[f"{login.origin}|{KEY}"] and "没登上" not in fakes.boxes()[0]


def test_he_says_it_after_a_sign_up_that_failed(login: Tool, fakes: Fakes) -> None:
    """注册没成（早就注册过了），生成的那个留在钥匙串里；他接着说了真的：填他说的，不填没生效的。换掉的那个留着一份。"""
    key = f"{login.origin}|lu@example.com"
    put(login, make=True)
    login.click('button "登录')
    made = fakes.keys()[key]
    (login.d / "secrets.json").write_text(json.dumps([{"value": "Pasted-one-99", "t_ms": 6, "hide": True}, {"value": "He-said-88", "t_ms": 5}]))
    assert put(login, named=True)[1].startswith("做了：用户在对话里说的密码")
    login.click('button "登录')
    assert Site.got[-1]["pw"] == "He-said-88" and fakes.keys() == {key: "He-said-88", f"{key}|旧": made}


def test_the_new_password_he_wants(login: Tool, fakes: Fakes) -> None:
    """他说了改成哪个：设新密码的那一格用他说的，不生成；旧的那一格不拿他说的去填。改成以后同一页上别处再要，是新的。"""
    fakes.keep(key := f"{login.origin}|{KEY}", "旧密码-000")
    (login.d / "secrets.json").write_text(json.dumps([{"value": "他要的-1", "t_ms": 5}]))
    Site.pages["/change"] = page("安全", """<form onsubmit="event.preventDefault(); done.textContent = '改好了 ' + [...this.querySelectorAll('input')].map((x) => x.value.length); this.reset()"><label>现在的密码 <input type=password></label><label>新密码 <input type=password></label><button>保存</button></form>
      <p id=done></p><form method=post action=/ok><label>删账号要密码 <input type=password name=pw></label><button>删掉</button></form>""")
    login.do("open", {"url": login.origin + "/change"})
    assert "钥匙串里存着的" in put(login, "现在的密码", named=True)[1] and "用户在对话里说的" in put(login, "新密码", make=True, named=True)[1]
    assert "改好了 7,5" in login.click('button "保存')[1] and fakes.keys() == {key: "他要的-1", f"{key}|旧": "旧密码-000"}
    assert "钥匙串里存着的" in put(login, "删账号要密码")[1] and login.click('button "删掉') and Site.got == [{"pw": "他要的-1"}] and fakes.boxes() == []


def test_again_on_the_next_page(login: Tool, fakes: Fakes) -> None:
    """设密码分两页的：下一页「再输一遍」填的是同一个。把登录的格子当成设新密码的填了，再照登录填：存着的换回去，填的是原来的。"""
    step = "<form method=post action=%s><label>%s <input type=password name=pw></label><button>登录</button></form>"
    Site.pages["/set"], Site.on = page("设密码", step % ("/next", "密码")), {"/next": page("确认", step % ("/end", "再输一遍")), "/end": HOME}
    login.do("open", {"url": login.origin + "/set"})
    again(login, make=True)
    again(login, what="再输一遍", make=True)
    assert len(Site.got) == 2 and Site.got[0] == Site.got[1] == {"pw": fakes.keys()[f"{login.origin}|{KEY}"]}
    fakes.keep(key := f"{login.origin}|b", "原来的-1")
    login.do("open", {"url": login.origin + "/"})
    assert "生成了" in put(login, account="b", make=True)[1] and "钥匙串里存着的" in again(login, account="b")[1]
    assert Site.got[-1]["pw"] == fakes.keys()[key] == "原来的-1"


def test_two_accounts_two_sites_two_tabs(login: Tool, fakes: Fakes) -> None:
    """两个账号、两个网站、两个标签页各算各的：一个没登上，不说另一个没登上；在别的标签页看到了没有密码格的页面，也不当这一个登上了。"""
    fakes.answers("甲-1", "甲-2", "乙-1", "另一个网站-1")
    Site.on, Site.pages["/home"] = {"/in": PLAIN.replace("</form>", "</form><a href=/home>看看别的</a>")}, HOME
    again(login)
    Site.tabs = [["t1"], ["t1", "t2"]]
    assert "新标签页" in login.click('link "看看别的')[1] and login.state["tab"] == "t2" and "你好" in login.shown
    Site.tabs = [["t1", "t2"], ["t1"]]
    assert "回到了还开着的一页" in login.click('link "登录')[1] and login.state["tab"] == "t1"
    assert "弹出的框里输的" in put(login)[1] and "多半不对" in fakes.boxes()[1]
    assert "弹出的框里输的" in put(login, account="乙")[1]
    login.do("open", {"url": login.origin.replace("127.0.0.1", "localhost") + "/"}, at={"site": "localhost"})
    assert "弹出的框里输的" in put(login)[1] and not any("多半不对" in x or "没登上" in x for x in fakes.boxes()[2:])


def test_filled_and_not_sent(login: Tool, fakes: Fakes) -> None:
    """填了还没按登录，又填一次：是同一回，不说没登上。"""
    fakes.answers("他输的-1")
    for _ in range(6):
        assert not put(login)[0]
    assert len(fakes.boxes()) == 1 and Site.got == []
    login.do("open", {"url": login.origin + "/"})                     # 没按登录就重新打开的，也不算没登上
    assert "钥匙串里存着的" in put(login)[1] and len(fakes.boxes()) == 1


def test_a_pad_that_sends_itself(login: Tool, fakes: Fakes) -> None:
    """填够位数网页自己交上去的：不说没填进去；还在要的，也是没登上，再问一次，两回为止。"""
    Site.pages["/pad"] = page("口令", "<label>口令 <input type=password maxlength=6 oninput=\"if (value.length === 6) { sent.textContent += 'x'; value = '' }\"></label><p id=sent></p>")
    fakes.keep(f"{login.origin}|{KEY}", "123456")
    login.do("open", {"url": login.origin + "/pad"})
    fakes.answers("654321")
    for n in (1, 2):
        bad, text = put(login, "口令")
        assert text.startswith("不知道：密码填了，格子马上又空了") and login.marks() == {"t", "hand"} and "x" * n in login.do("look")[1], text
    assert "连着填了两回" in put(login, "口令")[1] and len(fakes.boxes()) == 1
    bad, text = put(login, "口令", account="新的", make=True)          # 只收 6 位的：不生成
    assert bad and "最多收 6 位" in text and f"{login.origin}|新的" not in fakes.keys(), text


def test_the_name_next_to_the_cell(login: Tool, fakes: Fakes) -> None:
    """给的是格子的名字（label）那一块：填的是它的那一格。"""
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    assert not login.do("password", {"ref": next(k for k, i in login.state["items"].items() if i["type"] == "password" and i["role"] == "generic"), "account": KEY})[0]
    login.do("look")
    login.click('button "登录')
    assert Site.got[0]["pw"] == "存着的-1"


def test_a_cell_that_opens_when_clicked(login: Tool, fakes: Fakes) -> None:
    """点一下才让打字的格子（防浏览器自动填的网站常这样）。"""
    Site.pages["/shy"] = LOGIN.replace("%s", "readonly onclick=\"this.removeAttribute('readonly')\"")
    fakes.keep(f"{login.origin}|{KEY}", "存着的-1")
    login.do("open", {"url": login.origin + "/shy"})
    assert not again(login)[0] and Site.got[0]["pw"] == "存着的-1"
