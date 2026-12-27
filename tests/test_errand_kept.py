"""./do：填过的格子被网页清空、改掉了，它知不知道。一张编的挂号表，不露面的 WKWebView 里真的走一遍；不用模型，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from errand import dispatch
from test_errand import C, ERRAND, NODE, POST, S, SITE, T, Run, empty, home, inbox, run  # noqa: F401

COMBO = "combobox"
FORM = """<!doctype html><meta charset=utf-8><title>挂号</title><h1>预约挂号</h1><form method=post action="/">%s</form>
<script>
const box = document.getElementById('box'), list = document.getElementById('list'), dept = document.getElementById('dept'), mute = %s;
box?.addEventListener('click', () => { list.hidden = false; });
list?.addEventListener('click', (e) => { dept.value = e.target.textContent; (mute ? document.getElementById('shown') : box).textContent = dept.value; list.hidden = true; });
document.getElementById('site')?.addEventListener('change', () => { dept.value = ''; box.textContent = '请选择科室'; });
</script>"""


class Clinic(BaseHTTPRequestHandler):
    """三步都在一个网址、一个标题下。forgets：退回第二步，自己画的下拉就空了，原生的格子还在；mute：选了什么写在下拉旁边，
    下拉自己读出来一直是空的（react-select 那种）。"""
    got: dict = {}
    progress: list = []
    mode = "forgets"

    def page(self, step: str) -> str:
        g, pick = self.got, lambda name, opts: f'<select id="{name}" name="{name}" required><option value="">请选择</option>' + "".join(f"<option{' selected' * (self.got.get(name) == o)}>{o}</option>" for o in opts) + "</select>"      # noqa: E731
        if step == "1":
            return f'<h2>第一步</h2><label>就诊人 * <input name=who value="{g.get("who", "")}" required></label><button name=step value=2>下一步</button>'
        if step == "2":
            keep, attrs = g.get("dept", "") if self.mode == "mute" else "", "id=box role=combobox tabindex=0 aria-labelledby=lab aria-required=true aria-expanded=false"
            box = f"<span id=shown>{keep}</span><input {attrs} readonly>" if self.mode == "mute" else f"<div {attrs}>请选择科室</div>"
            return (f'<h2>第二步</h2><label>就诊日期 * <input type=date name=day value="{g.get("day", "")}" required></label><p><label>院区 * {pick("site", ["东院", "西院"])}</label></p><p><label>时段 * {pick("slot", ["上午", "下午"])}</label></p>'
                    f'<p><span id=lab>就诊科室 *</span>{box}<input type=hidden id=dept name=dept value="{keep}"></p>'
                    "<ul id=list role=listbox hidden><li role=option>内科</li><li role=option>骨科</li></ul>"
                    f'<label>备注 <input name=note value="{g.get("note", "")}"></label><button name=step value=1 formnovalidate>上一步</button><button name=step value=3>下一步</button>')
        if step == "3":
            return "<h2>第三步 核对</h2><p>请核对以后再提交。</p><button name=step value=2>返回修改</button><button name=step value=4>提交挂号</button>"
        return "<h2>挂号成功</h2><p>挂号编号 GH-20271。</p>"

    def do_GET(self) -> None:
        self.reply("1")

    def do_POST(self) -> None:
        sent = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode(), keep_blank_values=True).items()}
        step = sent.pop("step")
        Clinic.got = {**Clinic.got, **sent}
        if step in ("1", "2", "3"):
            Clinic.progress.append(("http://" + self.headers["Host"] + self.path, Clinic.phase, step, sent))
        self.reply(step)

    def reply(self, step: str) -> None:
        Clinic.phase = step
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((FORM % (self.page(step), json.dumps(self.mode == "mute"))).encode())

    def log_message(self, *a) -> None:
        pass


class Live(Run):
    """关卡和浏览器工具都是真的：模型的每一次调用照写好的来。"""

    def __init__(self, d: Path, home: Path, said: str, *, target: str) -> None:  # noqa: F811
        self.shown = ""
        super().__init__(d, said, target=target)
        self.p = subprocess.Popen([NODE, "browser.mjs"], cwd=ERRAND, env={**self.env, "HOME": str(home)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})

    def hook(self, event: str, **more) -> dict:
        state = (self.d / "state.json").read_text() if (self.d / "state.json").exists() else json.dumps(self.state)
        self.state = json.loads(state)                                # 浏览器工具写的那份，不拿这里的盖掉
        return super().hook(event, **more)

    def rpc(self, method: str, params: dict) -> dict:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())["result"]

    def do(self, tool: str, **args) -> tuple[str, str]:
        """一次调用：（关卡说的，它看到的话——拦下、停下来问的是原因，别的是工具回的加上关卡补的）。停下来问的当他点了头。"""
        say, why = self.pre(tool, args)
        if say == "deny":
            return say, why
        r = self.rpc("tools/call", {"name": tool, "arguments": self.updated})
        text, more = r["content"][0]["text"], dict(tool_name=f"mcp__errand__{tool}", tool_input=args, tool_use_id=f"t{self.n}")
        if r.get("isError"):
            self.hook("PostToolUseFailure", **more, error=text)
            return "failed", text
        if "网址：" in text:
            self.shown = text
        out = self.hook("PostToolUse", **more, tool_response={"llmContent": [{"text": text}]})
        return say, "\n".join(x for x in (why, text, out.get("hookSpecificOutput", {}).get("additionalContext")) if x)

    def ref(self, what: str) -> str:
        return re.search(rf"{what}.*?\[ref=(\w+)\]", self.shown)[1]

    def click(self, name: str) -> tuple[str, str]:
        return self.do("click", ref=self.ref(f'button "{name}"'))

    def put_in(self, what: str, value: str, source: str) -> tuple[str, str]:
        return self.do("fill", ref=self.ref(what), value=value, basis="said", source=source)

    def pick(self, value: str) -> str:
        assert self.do("click", ref=self.ref(f'{COMBO} "就诊科室'))[0] == "allow"
        say, text = self.put_in(f'option "{value}"', value, f"挂{value}")
        assert say == "allow", text
        return text


@pytest.fixture
def clinic():
    site = ThreadingHTTPServer(("127.0.0.1", 0), Clinic)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    Clinic.got, Clinic.progress, Clinic.mode = {}, [], "forgets"
    yield f"http://127.0.0.1:{site.server_port}/"
    site.shutdown()


@pytest.fixture
def live(clinic, home: Path, tmp_path: Path):  # noqa: F811
    r = Live(tmp_path, home, f"帮我在 {clinic} 给郑小满挂内科，2027-03-12 上午，去东院", target=clinic)
    yield r
    r.p.stdin.close()
    r.p.wait(20)


@pytest.fixture
def authorized_clinic(live, monkeypatch):
    """独立宿主仅授权这份合成的三步挂号表，控件替换后重新标记。"""
    perform = live.do

    def execute(tool, **args):
        before = len(Clinic.progress)
        if tool == "click":
            view = json.loads((live.d / "state.json").read_text())
        result = perform(tool, **args)
        if len(Clinic.progress) != before:
            # Only the private receiver can attest to a transition. Neither
            # browser text nor the final registration creates a progress receipt.
            (endpoint, phase, step, sent), = Clinic.progress[before:]
            ref, ident = args["ref"], f"t{live.n}"
            button = view["items"][ref]
            buttons = [i["ref"] for i in view["items"].values() if i["name"] == "step" and i["scope"] == button["scope"]]
            assert step == {"1": ["2"], "2": ["1", "3"], "3": ["2", "4"]}[phase][buttons.index(ref)]
            assert all(sent[i["name"]] == i["value"] for i in view["items"].values() if i["name"] in sent)
            row = live.rows("gate.jsonl")[-1]
            proof = dispatch.PostReceipt("s", ident, ref, endpoint, row["dispatch"], dispatch.target(view, ref))
            assert dispatch.reconcile_post(live.d, view, lambda: proof)
        if result[0] in ("allow", "ask") and tool in ("open", "click"):
            roles = {}
            for ref, item in live.state["items"].items():
                if item["role"] == "button":
                    roles[ref] = "change"
                elif item["name"] == "box":
                    roles[ref] = "navigate"
                elif item["name"] in ("who", "day", "site", "slot") or item["role"] == "option":
                    roles[ref] = "entry"
            live.bind(**roles)
        return result

    monkeypatch.setattr(live, "do", execute)


def to_the_check(r: Live, url: str) -> None:
    """填完两步，到核对那一步。"""
    assert r.do("open", url=url)[0] == "allow"
    assert r.put_in('textbox "就诊人', "郑小满", "郑小满")[0] == "allow" and r.click("下一步")[0] == "ask"
    for what, value, source in (('textbox "就诊日期', "2027-03-12", "2027-03-12 上午"), ('combobox "院区', "东院", "去东院"), ('combobox "时段', "上午", "2027-03-12 上午")):
        assert r.put_in(what, value, source)[0] == "allow"
    r.pick("内科")
    say, text = r.click("下一步")
    assert say == "ask" and "提交" in text and "第三步" in r.shown and "不是原来那样" not in text


def goes_back(r: Live) -> str:
    r.hook("UserPromptSubmit", prompt="时段改成下午", submitted_prompt="时段改成下午")
    say, text = r.click("返回修改")
    assert say == "ask" and "第二步" in text, text
    return text


def test_what_the_page_emptied_is_filled_again(live: Live, clinic, authorized_clinic) -> None:
    to_the_check(live, clinic)
    text = goes_back(live)
    assert "注意：这一页上你填过的 1 格不是原来那样了：「就诊科室」原来填的「内科」，现在空着。" in text
    assert "注意" not in live.do("look")[1]                                                        # 一个样子只说一次
    assert live.put_in('combobox "时段', "下午", "时段改成下午")[0] == "allow"
    say, why = live.click("下一步")
    assert say == "deny" and "「就诊科室」原来填的「内科」，现在空着" in why and "再点一次就放行" in why
    live.pick("内科")
    assert live.click("下一步")[0] == "ask"
    say, why = live.click("提交挂号")
    assert say == "ask" and "空着" not in why and "又变了" not in why and "就诊科室：内科" in why and "时段：下午" in why and "时段：上午" not in why
    assert "挂号成功" in live.shown and Clinic.got == {"who": "郑小满", "day": "2027-03-12", "site": "东院", "slot": "下午", "dept": "内科", "note": ""}


def test_the_second_press_goes_through_and_the_list_says_so(live: Live, clinic, authorized_clinic) -> None:
    """同一个样子再按就放行，框里最前面写着；翻走再回来、又空了的，重新拦。"""
    to_the_check(live, clinic)
    goes_back(live)
    assert live.click("下一步")[0] == "deny" and live.click("下一步")[0] == "ask"
    assert "第三步" in live.shown
    text = goes_back(live)
    assert "「就诊科室」原来填的「内科」，现在空着" in text and live.click("下一步")[0] == "deny" and live.click("下一步")[0] == "ask"
    say, why = live.click("提交挂号")
    assert say == "ask" and why.splitlines()[1] == "还空着的必填 1 处：就诊科室（填过「内科」，后来没了）" and "就诊科室：内科" not in why
    live.hook("Stop")
    assert "还空着：就诊科室" in json.dumps(live.rows("ledger.jsonl")[-1], ensure_ascii=False)


def test_a_box_that_never_shows_its_value_is_left_alone(live: Live, clinic, authorized_clinic) -> None:
    Clinic.mode = "mute"
    to_the_check(live, clinic)
    assert "注意" not in goes_back(live) and live.put_in('combobox "时段', "下午", "时段改成下午")[0] == "allow"
    assert live.click("下一步")[0] == "ask"
    say, why = live.click("提交挂号")
    assert say == "ask" and "空着" not in why and "又变了" not in why and "就诊科室：内科" in why
    assert Clinic.got["dept"] == "内科" and Clinic.got["slot"] == "下午"
    live.hook("Stop")
    assert "还空着" not in json.dumps([x for x in live.rows("ledger.jsonl") if x["kind"] == "errand.verdict"], ensure_ascii=False)


def test_one_cell_empties_another(live: Live, clinic, authorized_clinic) -> None:
    """换了院区，科室被网页清空，没再看一眼就点下一步：不点，再点时拦下，说清是哪一格。"""
    live.do("open", url=clinic)
    live.put_in('textbox "就诊人', "郑小满", "郑小满")
    live.click("下一步")
    live.put_in('textbox "就诊日期', "2027-03-12", "2027-03-12 上午")
    live.put_in('combobox "时段', "上午", "2027-03-12 上午")
    live.pick("内科")
    assert live.put_in('combobox "院区', "东院", "去东院")[0] == "allow"
    say, text = live.click("下一步")
    assert say == "failed" and "「就诊科室」刚才还有值，现在空了" in text and "第二步" in live.do("look")[1]
    say, why = live.click("下一步")
    assert say == "deny" and "「就诊科室」原来填的「内科」，现在空着" in why
    live.pick("内科")
    assert live.click("下一步")[0] == "ask" and Clinic.got["dept"] == "内科"


# ───────────── 不开浏览器的 ─────────────

def change(run: Run, label: str, **more) -> None:
    next(s for s in run.state["seen"].values() if s["label"] == label).update(more)


def press(run: Run, text: str, **more) -> tuple[str, str]:
    return run.put("b", "button", text, "change", type="submit", form=POST, **more).pre("click", {"ref": "b"})


def test_which_buttons_leave_the_page(run: Run) -> None:
    run.put("e1", T, "护照号码", "f4", required=True).filled("e1", "E76543210", "about_me", "f4")
    change(run, "护照号码", value="")
    for text in ("添加同行人", "查看须知"):
        # A genuine disclosure widget can expand with incomplete fields. A POST with the same text cannot.
        assert run.put("b", "button", text, "navigate", type="button", opens=True).pre("click", {"ref": "b"})[0] == "allow"
    for n, text in enumerate(("上一步", "返回修改", "取消", "下一步", "保存", "保存并继续", "提交申请", "Next", "Save and continue", "Submit", "添加同行人", "查看须知"), 1):
        change(run, "护照号码", since=n)                                                            # 每次都像刚翻回来
        say, why = press(run, text)
        assert say == "deny" and "「护照号码」原来填的「E76543210」，现在空着" in why, text
        assert press(run, text)[0] == "ask", text


def test_required_and_never_filled(run: Run) -> None:
    run.state["at"] = time.time() * 1000                                                            # 他说完话以后看的这一页
    empty_one = {"page": "基本信息", "group": "", "role": T, "value": "", "required": True, "secret": None, "look": 1, "since": 1}
    run.state["seen"] |= {"a": empty_one | {"label": "职业"}, "b": empty_one | {"label": "验证码", "secret": "验证码"}, "c": empty_one | {"label": "别的页上的", "look": 0}, "d": empty_one | {"label": "中间名", "required": False}}
    say, why = press(run, "下一步")
    assert say == "deny" and "这一页还有 2 格不对：「职业」必填，还空着；「验证码」必填，还空着，要用户自己填。" in why
    assert press(run, "下一步")[0] == "ask"
    run.state["seen"]["a"]["value"] = "教师"
    run.hook("UserPromptSubmit", prompt="验证码填好了", submitted_prompt="验证码填好了")
    assert press(run, "下一步")[0] == "deny"  # 说话本身不是回读
    run.state["seen"]["b"]["value"] = "（已填）"
    assert press(run, "下一步")[0] == "ask"


CASES = [      # 名字、种类、填的、填以前、现在、后来他说的、算没了、算变了
    ("清空了", T, "三点以后到", "", "", None, True, False),
    ("变回原来的默认值", S, "英国", "中国", "中国", None, True, False),
    ("改成了别的", S, "英国", "中国", "法国", None, False, True),
    ("只是多写了几个字", S, "上海", "", "上海（浦东）", None, False, False, "上海（浦东）"),
    ("日期换了写法", T, "2027-03-01", "", "2027年3月1日", None, False, False, "2027年3月1日"),
    ("数不一样", T, "2", "", "12", None, False, True),
    ("电话前面加了国家码", T, "13800138000", "", "+86 138 0013 8000", None, False, False, "+86 138 0013 8000"),
    ("去掉的勾又勾上了", C, "不勾", "勾上", "勾上", None, True, False),
    ("去掉的勾还是没勾", C, "不勾", "勾上", "", None, False, False),
    ("勾没了", C, "勾上", "", "", None, True, False),
    ("他叫清空的", T, "三点以后到", "", "", ("把到店说明清空吧", "k"), False, False),
    ("他说不填了", T, "三点以后到", "", "", ("到店说明不填了，别的照旧", "k"), False, False),
    ("他叫清空的是别的", T, "三点以后到", "", "", ("把发票抬头清空", "other"), True, False),
    ("他在问怎么空着", T, "三点以后到", "", "", ("到店说明怎么空着？", None), True, False),
]


@pytest.mark.parametrize("role,value,was,now,said,lost,other,read", [(*c[1:8], c[8] if len(c) > 8 else c[2]) for c in CASES], ids=[c[0] for c in CASES])
def test_what_counts_as_gone(monkeypatch, tmp_path, role, value, was, now, said, lost, other, read) -> None:
    monkeypatch.syspath_prepend(str(ERRAND))
    import kept
    f = {"key": "k", "label": "到店说明", "value": value, "was": was, "read": "" if value == "不勾" else read, "t": 10}
    s = {"group": "", "label": "到店说明", "value": now, "secret": None}
    # Fixtures supply the Agent's independent target, preserving the original words as case context only.
    empty = {said[1]} if said and said[1] else set()
    got = kept.turned([f], {"k": s}, empty)
    assert ("k" in got[0], "k" in got[1]) == (lost, other)
    assert kept.turned([f], {"k": s | {"blind": True}}, set()) == ({}, {})


def test_the_list_shows_the_page_as_it_is(run: Run) -> None:
    run.put("e1", T, "到店说明").put("e2", T, "递签城市", "delegate").put("e3", T, "停留天数", "delegate").put("e4", T, "入境日期", "entry").put("e5", T, "称谓", "delegate")
    run.filled("e2", "上海", "guess", "没写")
    run.filled("e3", "30", "page", "本次最多停留 30 天")
    run.filled("e4", "2027-03-01", "said", "2027-03-01")
    run.filled("e5", "Mr", "guess", "f2 写着男，英文称谓是 Mr")
    change(run, "递签城市", value="")
    change(run, "停留天数", value="15")
    change(run, "入境日期", value="2027年3月1日")
    change(run, "称谓", value="", required=True)
    press(run, "提交申请")
    say, text = press(run, "提交申请")
    lines = text.splitlines()
    assert say == "ask" and lines[1:6] == ["还空着的必填 1 处：称谓（填过「Mr」，后来没了）", "填了以后又变了的 3 处：", "  · 递签城市：现在空着，填的是「上海」", "  · 停留天数：现在是「15」，填的是「30」", "  · 入境日期：现在是「2027年3月1日」，填的是「2027-03-01」"]
    assert "我猜的" not in text and "推的" not in text


@pytest.mark.parametrize(("value", "now"), [
    ("上海", "上海（浦东）"), ("2027-03-01", "2027年3月1日"), ("13800138000", "+86 138 0013 8000"),
    ("2027-03-01", "2027-01-03"), ("A01", "A1"), ("11", "011"), ("1-2", "2-1"),
])
def test_later_changes_cannot_be_assumed_equivalent(monkeypatch, value, now):
    monkeypatch.syspath_prepend(str(ERRAND))
    import kept
    f = dict(key="k", value=value, was="", read=value)
    assert kept.turned([f], {"k": {"value": now}}, set()) == ({}, {"k": f})
