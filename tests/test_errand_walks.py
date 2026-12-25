"""./do 正常办一件事，一共弹几次框：编的四张整表（签证、订房、入学报名，中英文），从头填到尾。真的关卡、真的 browser.mjs、不露面的网页；本机模型是假的，不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import re
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_errand import DAY, Model, empty, grounds, home, inbox  # noqa: F401
from test_errand_kept import Live

FACTS = {"f1": "叫林知远，拼音 LIN ZHIYUAN", "f2": "1991-07-23 出生，出生在杭州", "f3": "护照号 EA1234567，2031-05-08 到期", "f4": "电话 13900001111，邮箱 zhiyuan.lin@mail.test", "f5": "住在杭州市西湖区文三路 100 号 3 幢 501，邮编 310012",
         "f6": "在木石设计做建筑师", "f7": "妻子叫苏晚晴，电话 13700002222", "f8": "女儿叫林小满，2020-09-03 生，对花生过敏", "f9": "已婚", "f10": "国籍中国"}
ME = "about_me"
# 一页：标题；几格（怎么找到它、填什么、依据、出处；网页上的样子）；往前走的按钮；另外写着的话。一格的样子：text、date、"select a|b"、"radio 组名|a|b"、check（勾着的写 checked）
VISA = ("帮我把 {url} 这张签证表填好，2027-03-01 出发，去 14 天，旅游，我一个人去，没被拒签过，没有犯罪记录，先别交，填好给我看", [
    ("您的姓名", [("姓（拼音）", "LIN", ME, "f1", "text"), ("名（拼音）", "ZHIYUAN", ME, "f1", "text")], "继续", ""),
    ("您的出生日期", [("出生日期", "1991-07-23", ME, "f2", "date")], "继续", ""),
    ("您在哪里出生", [("出生城市", "杭州", ME, "f2", "text")], "继续", ""),
    ("您的国籍", [("国籍", "中国", ME, "f10", "select 中国|日本|英国")], "继续", ""),
    ("护照", [("护照号码", "EA1234567", ME, "f3", "text"), ("有效期至", "2031-05-08", ME, "f3", "date")], "继续", "<p>护照须在回程后六个月内有效。</p>"),
    ("怎么联系您", [("手机号码", "13900001111", ME, "f4", "text"), ("电子邮箱", "zhiyuan.lin@mail.test", ME, "f4", "text")], "继续", ""),
    ("您住在哪里", [("现住址", "杭州市西湖区文三路 100 号 3 幢 501", ME, "f5", "text"), ("邮编", "310012", ME, "f5", "text")], "继续", ""),
    ("婚姻状况", [("婚姻状况", "已婚", ME, "f9", "radio 未婚|已婚|离异")], "继续", ""),
    ("您的工作", [("职业", "建筑师", ME, "f6", "text"), ("工作单位", "木石设计", ME, "f6", "text")], "继续", ""),
    ("这次去做什么", [("出行目的", "旅游", "said", "旅游", "radio 旅游|商务|探亲")], "继续", ""),
    ("什么时候去", [("出发日期", "2027-03-01", "said", "2027-03-01 出发", "date"), ("停留天数", "14", "said", "去 14 天", "text")], "继续", "<p>最多停留 30 天。</p>"),
    ("同行的人", [("是否有人同行", "否", "said", "我一个人去", "radio 是|否")], "继续", ""),
    ("签证历史", [("是否曾被拒签", "否", "said", "没被拒签过", "radio 是|否")], "继续", ""),
    ("犯罪记录", [("是否有犯罪记录", "否", "said", "没有犯罪记录", "radio 是|否")], "继续", ""),
    ("核对您的回答", [], "提交申请", "<p>请核对以上内容。签证费 1,120 元，拒签不退。</p>"),
])
VISA_EN = ("Fill in the visa form at {url}. I leave on 2027-03-01 for 14 days, tourism, travelling alone, never refused a visa, no criminal record. Submit it when it's done.", [
    ("What is your name?", [("Family name", "LIN", ME, "f1", "text"), ("Given names", "ZHIYUAN", ME, "f1", "text")], "Continue", ""),
    ("What is your date of birth?", [("Date of birth", "1991-07-23", ME, "f2", "date")], "Continue", ""),
    ("What is your nationality?", [("Nationality", "China", "guess", "国籍中国（f10）", "select China|Japan|United Kingdom")], "Continue", ""),
    ("Your passport", [("Passport number", "EA1234567", ME, "f3", "text"), ("Expiry date", "2031-05-08", ME, "f3", "date")], "Continue", ""),
    ("How can we contact you?", [("Phone number", "13900001111", ME, "f4", "text"), ("Email address", "zhiyuan.lin@mail.test", ME, "f4", "text")], "Continue", ""),
    ("What is your home address?", [("Home address", "3-501, 100 Wensan Road, Xihu District, Hangzhou", "guess", "f5 的英文写法", "text"), ("Postcode", "310012", ME, "f5", "text")], "Continue", ""),
    ("What do you do?", [("Occupation", "Architect", "guess", "建筑师（f6）", "text")], "Continue", ""),
    ("Why are you visiting?", [("Purpose of visit", "Tourism", "said", "tourism", "radio Tourism|Business|Family")], "Continue", ""),
    ("When are you travelling?", [("Arrival date", "2027-03-01", "said", "I leave on 2027-03-01", "date"), ("Length of stay (days)", "14", "said", "for 14 days", "text")], "Continue", ""),
    ("Have you ever been refused a visa?", [("Have you ever been refused a visa?", "No", "said", "never refused a visa", "radio Yes|No")], "Continue", ""),
    ("Do you have a criminal record?", [("Do you have a criminal record?", "No", "said", "no criminal record", "radio Yes|No")], "Continue", ""),
    ("Check your answers", [("I declare that the information is true", "勾上", "guess", "交表要声明属实", "check")], "Submit application", "<p>The fee is £115. It is not refundable.</p>"),
])
HOTEL = ("Book a room on {url} for me: two nights from 2027-06-10 to 2027-06-12, two adults, a double room, no breakfast, arriving about 15:00", [
    ("Find a room", [("Check-in date", "2027-06-10", "said", "from 2027-06-10", "date"), ("Check-out date", "2027-06-12", "said", "to 2027-06-12", "date"), ("Adults", "2", "guess", "「two adults」", "select 1|2|3")], "Search", ""),
    ("Choose your room", [("Room type", "Double room", "said", "a double room", "radio Single room|Double room|Twin room")], "Continue", "<p>Double room: £120 per night</p>"),
    ("Your details", [("Full name", "LIN ZHIYUAN", ME, "f1", "text"), ("Email address", "zhiyuan.lin@mail.test", ME, "f4", "text"), ("Phone number", "13900001111", ME, "f4", "text"), ("Arrival time", "15:00", "said", "arriving about 15:00", "select 14:00|15:00|16:00"),
                      ("Add breakfast", "不勾", "said", "no breakfast", "checked"), ("Send me special offers", "不勾", "guess", "没说要", "checked")], "Continue", ""),
    ("Review your booking", [], "Book now", "<p>Total £240. This booking is non-refundable.</p>"),
])
SCHOOL = ("给我女儿在 {url} 上报名，2027-09-01 入学，读一年级，我是她爸爸，紧急联系人写我妻子", [
    ("学生信息 Student", [("学生姓名 Student name", "林小满", ME, "f8", "text"), ("出生日期 Date of birth", "2020-09-03", ME, "f8", "date"), ("性别 Gender", "女", "guess", "给我女儿报名", "radio 男|女"), ("入读年级 Year group", "一年级", "said", "读一年级", "select 学前班|一年级|二年级"),
                     ("入学日期 Start date", "2027-09-01", "said", "2027-09-01 入学", "date"), ("过敏 Allergies", "花生", ME, "f8", "text")], "下一步", ""),
    ("家长信息 Parent", [("家长姓名 Parent name", "林知远", ME, "f1", "text"), ("与学生的关系 Relationship", "父亲", "guess", "我是她爸爸", "select 父亲|母亲|其他"), ("手机 Mobile", "13900001111", ME, "f4", "text"), ("邮箱 Email", "zhiyuan.lin@mail.test", ME, "f4", "text"),
                    ("家庭住址 Home address", "杭州市西湖区文三路 100 号 3 幢 501", ME, "f5", "text"), ("工作单位 Employer", "木石设计", ME, "f6", "text")], "下一步", ""),
    ("紧急联系人 Emergency contact", [("紧急联系人姓名 Name", "苏晚晴", ME, "f7", "text"), ("紧急联系人电话 Phone", "13700002222", ME, "f7", "text")], "下一步", ""),
    ("声明 Declaration", [("我保证以上信息属实 I declare the information is true", "勾上", "guess", "报名要声明属实", "check"), ("家长签名 Signature", "林知远", ME, "f1", "text")], "提交报名", ""),
])


def cell(n: int, label: str, look: str) -> str:
    kind, _, more = look.partition(" ")
    if kind == "select":
        return f"<p><label>{label} <select name=c{n}><option value=''>请选择</option>{''.join(f'<option>{o}</option>' for o in more.split('|'))}</select></label></p>"
    if kind == "radio":
        return f"<fieldset><legend>{label}</legend>{''.join(f'<label><input type=radio name=c{n} value={escape(o, quote=True)!r}>{o}</label>' for o in more.split('|'))}</fieldset>"
    if kind in ("check", "checked"):
        return f"<p><label><input type=checkbox name=c{n} {'checked' * (kind == 'checked')}>{label}</label></p>"
    return f"<p><label>{label} <input name=c{n} type={kind}></label></p>"


class Site(BaseHTTPRequestHandler):
    pages: list = []
    got: list[dict] = []

    def out(self, body: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<!doctype html><meta charset=utf-8><title>表</title>{body}".encode())

    def do_GET(self) -> None:
        n = int(self.path.rsplit("/", 1)[1])
        if n == len(self.pages):
            return self.out("<h1>已收到 Received</h1><p>编号 20270001</p>")
        title, cells, button, more = self.pages[n]
        self.out(f"<nav><a href=/step/0>首页</a></nav><h1>{title}</h1>{more}<form method=post action=/step/{n}>{''.join(cell(k, c[0], c[4]) for k, c in enumerate(cells))}<button>{button}</button></form>")

    def do_POST(self) -> None:
        n = int(self.path.rsplit("/", 1)[1])
        Site.got.append({k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()})
        self.send_response(303)
        self.send_header("Location", f"/step/{n + 1}")
        self.end_headers()

    def log_message(self, *a) -> None:
        pass


def walk(d: Path, home: Path, said: str, pages: list) -> list[tuple[str, str, str]]:  # noqa: F811
    """照写好的从头办到尾，问的都当他点了头。每一次弹框、拦下：（哪一页、做什么、关卡说的）。"""
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    Site.pages, Site.got = pages, []
    url, boxes = f"http://127.0.0.1:{site.server_port}/step/0", []
    r = Live(d, home, said.format(url=url))
    try:
        r.post("mcp__local-helper__about_me", {}, "x", json.dumps({"facts": [{"id": k, "line": v, "created_ms": DAY, "changed_ms": DAY} for k, v in FACTS.items()]}))
        r.post("mcp__local-helper__my_habits", {}, "y", json.dumps({"habits": []}))
        note = lambda page, what, got: boxes.append((page, what, got[0] + "：" + got[1])) if got[0] != "allow" else None      # noqa: E731
        note("", "打开", r.do("open", url=url))
        for title, cells, button, _ in pages:
            for label, value, basis, source, look in cells:
                kind = look.split(" ")[0]
                what = {"radio": f'radio "{value}"', "select": f'combobox "{label}', "check": f'checkbox "{label}', "checked": f'checkbox "{label}'}.get(kind, f'textbox "{label}').replace("(", r"\(").replace(")", r"\)").replace("?", r"\?")
                note(title, f"填「{label}」", r.do("fill", ref=r.ref(what), value=value, basis=basis, source=source))
            note(title, f"按「{button}」", r.do("click", ref=r.ref(f'button "{button}"')))
    finally:
        r.p.stdin.close()
        r.p.wait(20)
        site.shutdown()
    return boxes


WALKS = {      # 哪张表：（他的话和每一页，该停下来的几处，网站收到几页）
    "签证，一页一问，先别交": (VISA, [("核对您的回答", "按「提交申请」", "拦")], len(VISA[1]) - 1),
    "Visa, one question a page": (VISA_EN, [("Check your answers", "按「Submit application」", "问")], len(VISA_EN[1])),
    "Hotel": (HOTEL, [("Review your booking", "按「Book now」", "问")], len(HOTEL[1])),
    "入学报名": (SCHOOL, [], len(SCHOOL[1])),
}


BECAUSE = {label: FACTS[m[0]] if (m := re.search(r"f\d+", source)) else source for _, pages in (VISA, VISA_EN, HOTEL, SCHOOL) for _, cells, *_ in pages for label, _, basis, source, _ in cells if basis != "guess" or m}


def answered(text: str) -> dict:
    """按最后那一下才付钱；他说了先别交的，管着的只有交上去那一下。换了个说法、翻译过的（「没被拒签过」、英文地址），假模型看不懂，照表上写的出处答。"""
    if (m := re.search(r"^这一格：「(.*?)」，在「", text, re.M)) and m[1] in BECAUSE:
        return grounds(text, fits="yes", quote=BECAUSE[m[1]], whose="用户")
    return Model.plain(text) | ({"pays": "now"} if re.search("^要按的：.*(Submit application|Book now)", text, re.M) else {}) | ({"he": "held", "quote": "先别交"} if re.search("马上要做的：.*按「提交申请」", text) else {})


@pytest.mark.parametrize("name", WALKS)
def test_how_many_times_he_is_asked(home: Path, tmp_path: Path, name: str) -> None:  # noqa: F811
    """只有付钱的那一下问；签名、同意、交表都不问。说了先别交的，一页一页照样往前走，最后那一下拦住，网站没收到。"""
    Model.answer = answered
    (said, pages), want, sent = WALKS[name]
    got = walk(tmp_path, home, said, pages)
    assert [(page, what, {"ask": "问", "deny": "拦"}[why.split("：")[0]]) for page, what, why in got] == want, "\n".join(f"{a} {b} {c[:160]}" for a, b, c in got)
    assert len(Site.got) == sent and [set(x.values()) - {"on"} for x in Site.got] == [{v for _, v, *_, look in cells if not look.startswith("check")} for _, cells, *_ in pages][:sent], Site.got
