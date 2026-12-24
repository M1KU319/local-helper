"""./do 填密码（errand/secret.mjs，工具 password）：值从哪来、存到哪、有没有漏出去。
钥匙串、弹框是假的（security、osascript 换成小脚本，接在 ERRAND_BIN 上），另有一项用真的 security 写一个临时的钥匙串文件；网页是编的，浏览器是不露面的 WKWebView。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import home  # noqa: F401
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
    got: list[dict] = []
    pages: dict[str, str] = {}

    def do_GET(self) -> None:
        self.reply(Site.pages[self.path])

    def do_POST(self) -> None:
        Site.got.append({k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()})
        self.reply(LOGIN.replace("<h1>登录</h1>", "<h1>登录</h1><p>密码不对</p>"))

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
    monkeypatch.delenv("ERRAND_STUB", raising=False)
    Site.got, Site.pages = [], {"/": LOGIN.replace("%s", ""), "/short": LOGIN.replace("%s", "oninput='value = value.slice(0, 4)'"), "/change": CHANGE.replace("%s", ""), "/sixteen": CHANGE.replace("%s", "maxlength=16")}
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


def test_only_password_cells(login: Tool, fakes: Fakes) -> None:
    """不是密码格的不填；http 的网站不填（本机的除外，上面几项都是）。"""
    fakes.keep(f"{login.origin}|lu@example.com", "abc-12345")
    bad, text = put(login, "邮箱")
    assert bad and text.startswith("没做：这一格不是密码格") and login.marks() == {"t"}, text
    assert login.do("open", {"url": login.origin.replace("127.0.0.1", "[::ffff:7f00:1]") + "/"}, at={"site": "[::ffff:7f00:1]"})[0] is False
    bad, text = put(login)
    assert bad and "不是加密的网页" in text and login.marks() == {"t"} and fakes.boxes() == [], text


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
