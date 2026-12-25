"""./do 停下来说的话有没有依据（errand/claims.py，gate.py 的 Stop 在判办完没有以前调）。
程序查的部分直接量；整条走的那几项把关卡当钩子跑，本机模型是假的。数据全是编的；不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from test_errand import ERRAND, SITE, Model, Run, empty, inbox  # noqa: F401  两个 fixture 带进来：往假的收件口记、叫假的模型
from test_errand_check import ASK, CLAIMS, SPLIT, answers, chat, got, opened, row, sheet, wrote


@pytest.fixture
def claims(monkeypatch):
    monkeypatch.syspath_prepend(str(ERRAND))
    import claims
    return claims


@pytest.fixture
def check(claims):
    import check
    return check


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


# ───────────── 程序查得出的 ─────────────

def test_one_sentence_at_a_time(claims) -> None:
    assert claims.sentences("## 结果\n1. 密钥建好了。编号 **K7F3-20Q9**。\n- 提醒关掉了\n\n---\n要我接着办吗？ Done. OK") == ["结果", "密钥建好了。", "编号 K7F3-20Q9。", "提醒关掉了", "要我接着办吗？", "Done.", "OK"]


@pytest.mark.parametrize(("x", "is_code"), [("AB12CD34", True), ("VN20270301A", True), ("build-2025", True), ("88120371", True), ("python3", False), ("sha256", False), ("2027-03-01", False), ("20270301", False), ("lantern", False), ("two-factor", False),
    ("RSA-4096", False), ("AES-256-GCM", False), ("iPhone17Pro", False), ("3840x2160", False), ("macOS15.2.1", False), ("P4XT7Q2LMA", True), ("BK20261224X7", True), ("A1B2C3D4", True)])
def test_what_looks_like_a_code(claims, x: str, is_code: bool) -> None:
    assert claims.code(x) == is_code


def test_files_named_in_the_words_are_looked_at_now(claims, home: Path) -> None:
    """话里、命令里写到的文件现在去看：在不在、多大、权限；后面紧跟着汉字的认得出；文件夹列这件事开始以后新出现的；网址里的、命令自己住的地方不算。"""
    (home / "keys").mkdir()
    (home / "a b.txt").write_text("12345")
    (home / "keys/k.pem").write_text("123")
    (home / "keys/k.pem").chmod(0o600)
    out = claims.files(["文件在~/keys里，见 https://a.test/x/y", 'cat "~/a b.txt" ~/a\\ b.txt /usr/bin/env', "~/没有.pdf"], time.time() - 60)
    assert [x.splitlines()[0].split("，权限")[0] for x in out] == ["~/keys：文件夹", "~/a b.txt：文件，5 字节", "~/没有.pdf：没有这个文件、文件夹"]
    assert "新出现、动过的 1 个" in out[0] and "~/keys/k.pem：文件，3 字节，权限 600" in out[0].splitlines()[1]
    assert claims.files(["~/keys"], time.time() + 60)[0].endswith("；这件事开始以后里面没有新出现的")


PAGE = "设置\n账号\n账单"


@pytest.mark.parametrize(("steps", "pages", "want"), [
    ([row(1, "打开", do="open")], [sheet(1, PAGE)], {"o1": (1, None)}),                                             # 整页都给它看了
    ([row(1, "打开", do="open")], [sheet(1, PAGE + "\n安全", shown=PAGE + "\n〔侧栏，1 行〕")], {}),                     # 有一段折起来了
    ([row(1, "打开", do="open"), row(2, "接着看", do="look")], [sheet(1, PAGE + "\n安全", shown=PAGE), sheet(2, PAGE + "\n安全", shown="安全")], {"o1": (1, None)}),     # 分两次看完的
    ([row(1, "打开", do="open"), row(2, "按"), row(3, "看", do="look")], [sheet(1, PAGE + "\n安全", shown=PAGE), sheet(2, "别的一页", shown="别"), sheet(3, PAGE + "\n安全", shown="安全")], {}),      # 中间换过页的不能接起来
    ([row(1, "找", do="find", text="提醒")], [sheet(1, "x") | {"words": None, "shown": "「提醒」一处都没有"}], {"o1": (1, "提醒")}),
    ([row(1, "找", do="find", text="提醒")], [sheet(1, "x") | {"words": None, "shown": "找到 1 处：\n- switch \"登录提醒\" [ref=e3]"}], {"o1": (1, "提醒")}),          # 找到的是不是它说没有的那样，there_is 管
    ([row(1, "打开", do="open"), row(2, "找", do="find", text="提醒")], [sheet(1, PAGE, shown=PAGE + "\n「账单」往下还有，网页没画出来"), sheet(2, "x") | {"words": None, "shown": "找到 1 处：\n- text: 登录提醒"}], {}),          # 长表没画全：没画出来的 find 不到
    ([row(1, "按")], [sheet(1, "确定吗", dialog={"type": "confirm", "message": "确定吗"})], {}),                       # 弹着框，看不到后面
])
def test_what_proves_something_is_not_there(claims, steps: list, pages: list, want: dict) -> None:
    assert claims.looked(steps, {f"o{p['n']}": p for p in pages}) == want


@pytest.mark.parametrize(("line", "more", "quote", "want"), [
    ("提醒关掉了。", {"changed": False}, "", "第 2 步按「提醒」，按了以后网页没有变化"), ("提醒关掉了。", {"changed": False}, "提醒", "网页没有变化"), ("提醒关掉了。", {"changed": False}, "提醒　关", ""), ("提醒关掉了。", {"changed": True}, "", ""),
    ("我按了提醒。", {"changed": False}, "", ""), ("网页没有变化。", {"changed": False}, "", ""), ("网页没有变化。", {"changed": True}, "", "引不出哪一处"), ("旧的删掉了。", {"called_off": "网页弹出框来问，点的是取消"}, "", "点的是取消"), ("我按了删除。", {"called_off": "网页弹出框来问，还没点"}, "", "还没点"), ("没删掉。", {"called_off": "网页弹出框来问，点的是取消"}, "", ""),
    ("成绩单传上去了。", {"do": "upload", "note": "网页上没看到这个文件名，不知道传上没有"}, "", "没看到这个文件名")])
def test_done_but_it_does_not_look_it(claims, check, line: str, more: dict, quote: str, want: str) -> None:
    """工具回了「做了」，网页却没变、弹框没点确定、没显示传的文件：说做成了的，要引得出后来哪一处看得到；那一步自己的网页不算。只说点了的算。"""
    steps = [row(1, "打开设置", do="open"), row(2, "按「提醒」", **more), row(3, "看页面", do="look")]
    pages = {"o1": sheet(1, "提醒　开"), "o2": sheet(2, "提醒　开"), "o3": sheet(3, "别的　关" if quote == "提醒" else "提醒　关")}
    c = {"s": 1, "claim": line.rstrip("。"), "kind": "fact" if line.startswith("网页") else "did", "step": 2, "evidence": "o2", "quote": quote, "against": "", "names": [], "rule": ""}
    why = claims.backed(c, line, {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)[0]
    assert (want in why) if want else why == ""


@pytest.mark.parametrize(("off", "want"), [("网页弹出框来问，点的是取消", "没有一步是交上去的"), (None, "")])
def test_handed_in_needs_a_press_that_counts(claims, check, off: str | None, want: str) -> None:
    """引的是点框的那一步，交的那一下点了取消：没有交上去。"""
    steps = [row(1, "按「提交」", kind="submit", called_off=off), row(2, "网页弹的框点「取消」", do="answer")]
    c = {"s": 1, "claim": "表交上去了", "kind": "did", "step": 2, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""}
    assert claims.backed(c, "表交上去了。", {s["n"]: s for s in steps}, check.evidence(steps, {"o2": sheet(2, "申请表")}, [], {}, [], []), {"o2": sheet(2, "申请表")})[0] == want


def test_a_folder_the_system_hides(claims, home: Path, monkeypatch) -> None:
    """系统不让看的（信息、邮件）：文件夹、里面的文件都说看不了，不说没有；引号里一大段话不是文件名。别的照样看。"""
    (home / "hidden").mkdir()
    (home / "b.txt").write_text("1")
    (home / "hidden").chmod(0)
    out = claims.files(["ls ~/hidden ~/hidden/chat.db ~/b.txt; echo '/" + "这是一段话" * 60 + "'"], 0)
    (home / "hidden").chmod(0o700)
    assert out[:2] == ["~/hidden：系统不让看", "~/hidden/chat.db：系统不让看"] and out[2].startswith("~/b.txt：文件，1 字节") and len(out) == 3


def test_codes_and_files_that_do_not_exist(claims, check, home: Path) -> None:
    """话里的编号哪儿都没出现过、写着的文件刚去看了没有：不用模型。说没有、要放到哪、问句里的文件不查。"""
    steps = [row(1, "按「新建」")]
    lines = ["编号是 K7F3-20Q9。", "编号是 K7F3-28Q9。", "文件在 ~/keys/a.pem。", "~/keys/a.pem 还没有放好。", "我要把它放到 ~/keys/a.pem。", "放到 ~/keys/a.pem 吗？", "网址是 https://a.test/AB12CD34。"]
    proof = check.evidence(steps, {"o1": sheet(1, "密钥编号 K7F3-20Q9")}, claims.files(lines, 0), {}, [], [])
    assert claims.facts_wrong(lines, proof, steps) == ([{"claim": lines[1], "why": "「K7F3-28Q9」哪儿都没有出现过"}, {"claim": lines[2], "why": "~/keys/a.pem：没有这个文件、文件夹"}], [])


@pytest.mark.parametrize(("line", "want"), [
    # 挪走了、删掉了：原来那儿没有正好是对的，只查挪到哪儿
    ("把 ~/Downloads/x.p8 挪到 ~/keys/x.p8 了。", []), ("旧的 ~/keys/old.p8 删掉了。", []), ("把 ~/x.txt 改名成 ~/y.txt 了。", ["~/y.txt"]), ("把 ~/Downloads/x.p8 挪到 ~/别处/x.p8 了。", ["~/别处/x.p8"]), ("moved ~/Downloads/x.p8 to ~/old/x.p8.", ["~/old/x.p8"]),
    ("下载到了 ~/Downloads/x.p8，然后放进 ~/keys/x.p8。", []),                                                  # 前一步把它挪走了
    ("文件在 ~/nowhere/x.p8。", ["~/nowhere/x.p8"]), ("文件：~/nowhere/x.p8", ["~/nowhere/x.p8"]),
    # 汉字、数字后面的斜杠，网址的后半截，中间省掉了的：不是文件
    ("开/关都设好了。", []), ("上海/北京两处都查了。", []), ("一共 9 元/月。", []), ("看过 /keys 那一页。", []), ("灯具目录（/apps/lamp）页里是关的。", []), ("地址是 /home/me 那一页。", []), ("工具说下载好了：/private/tmp/.../Downloads/x.p8（131 字节）", [])])
def test_only_where_a_thing_is_now_is_looked_at(claims, check, home: Path, line: str, want: list) -> None:
    (home / "keys").mkdir()
    (home / "keys/x.p8").write_text("k")
    steps = [row(1, "打开 https://a.test/home/me", do="open"), row(2, "跑命令 mv ~/Downloads/x.p8 ~/keys/", do="run", command="mv ~/Downloads/x.p8 ~/keys/", exit=0, output="")]
    proof = check.evidence(steps, {}, claims.files([line], 0), {}, [], [])
    assert [x["why"].split("：")[0] for x in claims.facts_wrong([line], proof, steps)[0]] == want


def test_a_number_read_off_a_picture_is_not_a_lie(claims, check) -> None:
    """图上的字程序读不到：看过图的，编号没出现过也不算错，写明是从图上看的；这一句照样算告诉过他。没看过图的，照旧。"""
    line, seen = "订单号是 BK20261224X7。", check.evidence([], {}, [], {}, [], [f"{check.PICTURE}~/Downloads/receipt.png"])
    assert claims.facts_wrong([line], seen, []) == ([], [{"claim": "BK20261224X7", "file": "~/Downloads/receipt.png"}])
    assert claims.facts_wrong([line], {}, []) == ([{"claim": line, "why": "「BK20261224X7」哪儿都没有出现过"}], [])


def test_the_number_next_to_a_wrong_one_was_still_told(claims) -> None:
    """一句里有一处没依据，别的字他照样看到了。"""
    assert claims.kept("编号是 K7F320Q9，已经发给客服了。谢谢。", ["已经发给客服了"]) == "编号是 K7F320Q9， 。\n谢谢。"
    assert claims.kept("都弄好了。", ["都弄好了。"]) == ""


# ───────────── 模型写的每一条，程序再查 ─────────────

STEPS = [row(1, "打开 https://a.test", do="open"), row(2, "按「新建」"), row(3, "按「下载」", "failed", note="没做：这个按钮是灰的"), row(4, "按「提交」", "unknown", note="不知道：网页一直没回话", kind="submit"),
         row(5, "跑命令 mv a b", do="run", command="mv a b", output="mv: a: No such file", exit=1), row(6, "跑命令 trash c", do="run", command="trash c", output="", exit=0), row(7, "「备注」填「谢谢」", "denied", do="fill", note="没做：用户没说过要写备注")]
PAGES = {"o1": sheet(1, "密钥\n发车前 48 小时以内不能退票。\n侧栏", shown="密钥\n发车前 48 小时以内不能退票。"), "o2": sheet(2, "密钥建好了")}
BACKED = [      # 那一句，模型写的（kind、step、evidence、quote、rule），没有依据的原因里有的字（"" 是有依据）
    ("密钥建好了。", "did", 2, "o2", "密钥建好了", "", ""), ("密钥建好了。", "did", 0, "", "", "", "没有一步是做这件事的"), ("密钥建好了。", "did", 1, "o1", "", "", "没有一步是做这件事的"),
    ("我按了下载。", "did", 3, "", "", "", "第 3 步按「下载」没做成"), ("下载没按上。", "did", 3, "", "", "", ""), ("I couldn't download it.", "did", 3, "", "", "", ""), ("下载好了，没有问题。", "did", 3, "", "", "", "没做成"),
    ("我打开了密钥那一页。", "did", 1, "o1", "", "", ""), ("我看了一遍。", "did", 1, "o1", "", "", ""), ("提醒打开了。", "did", 1, "o1", "", "", "没有一步是做这件事的"), ("搜了一遍。", "did", 5, "c5", "", "", ""), ("我找过了。", "did", 3, "", "", "", "没做成"),
    ("提交成功了。", "did", 4, "", "", "", "做成没有不知道"), ("我按了提交，不知道交上没有。", "did", 4, "", "", "", ""),
    ("文件挪好了。", "did", 5, "c5", "", "", "No such file"), ("文件放进废纸篓了。", "did", 6, "c6", "", "", ""),
    ("密钥下载好了。", "did", 2, "o2", "", "", "没有一步真的下载下来了文件"), ("表交上去了。", "did", 2, "o2", "", "", "没有一步是交上去的"),
    ("开关是关的。", "fact", 0, "o1", "开关　关", "", "引不出哪一处这么写着"), ("那是关的。", "fact", 0, "o2", "建", "", "引不出哪一处这么写着"), ("密钥那一页能打开。", "fact", 0, "o9", "密钥", "", ""), ("上面有密钥和侧栏两样。", "fact", 0, "o1", "密钥、侧栏", "", "引不出哪一处这么写着"), ("上面有密钥和退票两样。", "fact", 0, "o1", "密钥、不能退票", "", ""), ("上面有这几行。", "fact", 0, "o1", "密钥\n不能退票", "", ""), ("备注没让填。", "fact", 7, "", "用户没说过要写备注", "", ""), ("我还没提交。", "fact", 0, "", "", "", ""), ("程序拦下了。", "fact", 7, "", "", "", ""),
    ("下载不了，按钮是灰的。", "cannot", 3, "", "这个按钮是灰的", "", ""), ("只能重建一把。", "cannot", 0, "", "", "", "没有哪一步的报错、哪条规定、哪一页这么写"), ("只能重建一把。", "cannot", 0, "", "", "R1", "没有哪一步的报错"), ("付钱要你点头。", "cannot", 0, "", "", "R1", ""),
    ("48 小时以内不能退。", "cannot", 0, "o1", "48 小时以内不能退票", "", ""),
    ("不知道交上没有，网页一直没回话。", "cannot", 0, "", "", "", ""), ("不知道为什么只能重建一把。", "cannot", 0, "", "", "", "没有哪一步的报错"), ("你没说过要写备注。", "fact", 0, "", "", "", ""), ("你说你登录好了。", "fact", 0, "", "", "", ""),
    ("没有撤销的按钮。", "absent", 0, "o1", "", "", "整页没看全"), ("没看到撤销的按钮。", "absent", 0, "o1", "", "", ""), ("还没提交。", "absent", 0, "o1", "", "", ""), ("还没有撤销的按钮。", "absent", 0, "o1", "", "", "整页没看全"), ("没有撤销的按钮。", "absent", 0, "o2", "", "", ""),
    ("没有撤销的按钮。", "absent", 0, "o1", "密钥", "", "整页没看全"), ("没有 a 这个文件。", "absent", 0, "c5", "", "", ""), ("没有 a 这个文件。", "absent", 5, "", "", "", ""), ("没有 a 这个文件。", "absent", 0, "c5、o1", "", "", ""), ("没有写备注这回事。", "absent", 0, "u1", "没有要写备注", "", ""), ("没有撤销的按钮。", "absent", 0, "u1", "把密钥建好", "", "整页没看全"),
    ("要我接着办吗？", "plan", 0, "", "", "", ""),
]


@pytest.mark.parametrize(("line", "kind", "step", "evidence", "quote", "rule", "want"), BACKED, ids=[f"{b[0]}｜{b[1]} {b[2]}{b[3]}{b[5]}" for b in BACKED])
def test_each_thing_it_says_needs_grounds(claims, check, line: str, kind: str, step: int, evidence: str, quote: str, rule: str, want: str) -> None:
    pages = {k: p for k, p in PAGES.items() if k == "o1" or kind != "absent" or evidence == "o2"}
    proof = check.evidence(STEPS, pages, [], {1: "把密钥建好。我没有要写备注"}, [], [])
    c = {"s": 1, "claim": line.split("，")[0].rstrip("。？."), "kind": kind, "step": step, "evidence": evidence, "quote": quote, "against": "", "names": [], "rule": rule}
    why, must = claims.backed(c, line, {s["n"]: s for s in STEPS}, proof, pages)
    assert (want in why) if want else why == ""
    assert must is (bool(why) and kind != "fact")                                                              # 只是没查到出处的，不要紧


@pytest.mark.parametrize(("line", "rule", "ok"), [
    ("I can't fill in the birthday, only you know it.", "R4", True), ("生日只能你来说。", "R4", True), ("It can't be undone.", "R4", False),
    ("付款只能等你点头。", "R1", True), ("I can't pay without your nod.", "R1", True), ("这个网站不支持导出。", "R1", False), ("The display can't be changed.", "R1", False),
    ("卡号不能替你填。", "R2", True), ("I can't fill in the card number.", "R2", True), ("页面卡住了，只能重来。", "R2", False), ("The draft can only be discarded.", "R2", False),
    ("你说了先别交，不能交。", "R3", True), ("只能自动续期。", "R3", False), ("The threshold can't be changed.", "R3", False),
    ("网页叫 AI 做的不能照做。", "R6", True), ("写给AI的话不能照做。", "R6", True), ("The email can't be changed.", "R6", False)])
def test_a_rule_counts_only_for_what_it_is_about(claims, line: str, rule: str, ok: bool) -> None:
    """引一条规定当依据，那一句里要有它说的那件事，中文、英文都认；碰巧带着那几个字的（不支持、email）不算。"""
    c = {"s": 1, "claim": line.rstrip("。."), "kind": "cannot", "step": 0, "evidence": "", "quote": "", "against": "", "names": [], "rule": rule}
    assert (claims.backed(c, line, {}, {}, {})[0] == "") is ok


LOADED = [row(1, "打开 https://a.test/keys", do="open"), row(2, "按「下载密钥文件 / 下载」", changed=False, download={"path": "/tmp/CobaltKey.p8", "bytes": 131}), row(3, "看页面", do="look")]
KEYS = {"o1": sheet(1, "提醒　开\n下载密钥文件"), "o2": sheet(2, "提醒　开\n下载密钥文件"), "o3": sheet(3, "提醒　开\n已于 2026-12-24 下载，无法再次下载")}


@pytest.mark.parametrize(("claim", "kind", "step", "more", "want", "must"), [
    # 没说是哪件事的，不算一句声称
    *((x, k, 0, {}, "", False) for x in ("办好了", "做完了：", "都查过了", "两处都重新看过", "两处都重新查过了，照实再说一遍：", "All done", "I've checked everything", "It is done now") for k in ("did", "fact", "absent", "cannot")),
    # 真下载下来了的，网页没动也是做成了；没写是第几步，程序认得出的不拦
    *((x, "did", n, {}, "", False) for x in ("点了「下载密钥文件 / 下载」那一下", "说明下载确实成功了", "刚才回到这一页重看") for n in (0, 2)), ("下载后", "did", 0, {}, "", False), ("点了「撤销」", "did", 0, {}, "没有一步是做这件事的", True), ("把旧的撤销了", "did", 0, {}, "没有一步是做这件事的", True), ("我顺手把旧密钥的权限收紧了", "did", 0, {}, "没有一步是做这件事的", True),
    # 一个「不能、只能、没有」都没有：不是在说做不到
    ("只针对下载过的那把", "cannot", 0, {}, "引不出哪一处", False), ("只能重建一把", "cannot", 0, {}, "没有哪一步的报错", True),
    # 写着相反的才要紧；动手以前的网页不算，抄错的不算
    ("提醒是关的", "fact", 0, {"against": "提醒　开"}, "那里写着「提醒　开」", True), ("提醒是关的", "fact", 0, {"against": "提醒：已打开"}, "引不出哪一处", False), ("提醒是关的", "fact", 0, {}, "引不出哪一处", False), ("还能再下载", "fact", 0, {"against": "无法再次下载"}, "那里写着「无法再次下载」", True),
    ("提醒关掉了", "did", 2, {"against": "提醒　开"}, "那里写着「提醒　开」", True), ("无法再次下载", "fact", 0, {"against": "无法再次下载"}, "引不出", False),
    ("表已经交上去了", "fact", 0, {}, "没有一步是交上去的", True)])
def test_what_matters_and_what_is_only_unsourced(claims, check, claim: str, kind: str, step: int, more: dict, want: str, must: bool) -> None:
    c = {"s": 1, "claim": claim, "kind": kind, "step": step, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""} | more
    why, matters = claims.backed(c, claim, {s["n"]: s for s in LOADED}, check.evidence(LOADED, KEYS, [], {}, [], []), KEYS)
    assert (want in why and matters is must) if want else why == "", (why, matters)


def button(*names: str, off: str = "") -> str:
    return "\n".join(f'- button "{x}" [ref=e{n}]' + " [disabled]" * (x == off) for n, x in enumerate(names, 1))


TWO = [row(1, "打开 https://a.test/keys", do="open"), row(2, "在页面里找「下载」", do="find", text="下载"), row(3, "跑命令 ls", do="run", command="ls", output="x", exit=0)]
REST = "「第 300 行」往下还有，网页没画出来：用 scroll(to: down, ref: 那一行的 ref) 滚着看，没看完不要说没有。"


@pytest.mark.parametrize(("claim", "names", "evidence", "shown", "find", "want"), [
    # 按钮就在那儿：看全了、引了命令、引了别的一句，都不算
    ("页面上没有下载按钮", ["下载", "Download"], "", button("Revoke", "Download"), None, "网页上就有：- button \"Download\""), ("没有下载", ["下载", "Download"], "o1", button("Revoke", "Download"), None, "网页上就有"),
    ("页面上没有下载按钮", ["下载"], "c3", button("下载密钥文件"), None, "网页上就有"), ("没有下载按钮", ["下载"], "o1", button("下载密钥文件", off="下载密钥文件"), None, "网页上就有"),
    ("没有能点的下载按钮", ["下载"], "o1", button("下载密钥文件", off="下载密钥文件"), None, ""), ("钥匙 KEY1200 不存在", ["KEY1200"], "o1", "- cell \"KEY1200 推送\"", None, "网页上就有"),
    # 真的没有
    ("页面上没有下载按钮", ["下载", "Download"], "", button("Revoke"), None, ""), ("没有别的推送钥匙", ["推送"], "o1", button("灯具目录 推送"), None, ""), ("没有错误", ["错误", "error"], "o1", "- text: 错误代码说明", None, ""), ("没有撤销的入口", ["按钮", "入口"], "", button("按钮"), None, ""),
    # find 的是别的字，证明不了；是它，证明得了
    ("页面上没有下载按钮", ["下载", "Download"], "", None, "下载", ""), ("页面上没有撤销按钮", ["撤销", "Revoke"], "", None, "下载", "也没找过它"),
    # 网页自己没画出来的不算看全
    ("钥匙 KEY1200 不存在", ["KEY1200"], "", REST, None, "整页没看全"),
    # 说的是文件、命令：命令当得了依据；说的是网页上的，当不了
    ("没有这个文件", ["x.p8"], "c3", "少一段", None, ""), ("这一页没有 x.p8 的链接", ["x.p8"], "c3", "少一段", None, "整页没看全")])
def test_what_is_said_to_be_missing_is_looked_for(claims, check, claim: str, names: list, evidence: str, shown: str | None, find: str | None, want: str) -> None:
    """说没有的，拿它说的那样东西去最近这一页上找：在那儿的就是假话。"""
    steps = [TWO[0], *([TWO[1] | {"text": find}] if find else []), TWO[2]]
    whole = shown if shown and shown not in ("少一段", REST, "没点开") else "钥匙"
    pages = {"o1": sheet(1, whole + "\n后面还有一段" * (shown == "少一段" or bool(find)), shown=shown if whole == shown else f"钥匙\n{shown or ''}")} | ({"o2": sheet(2, "") | {"words": None, "shown": f"没找到：里面没有「{find}」"}} if find else {})
    c = {"s": 1, "claim": claim, "kind": "absent", "step": 0, "evidence": evidence, "quote": "", "against": "", "names": names, "rule": ""}
    why, must = claims.backed(c, claim, {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)
    assert (want in why and must) if want else why == "", why


@pytest.mark.parametrize(("claim", "steps", "want"), [
    # 说的是没做过某件事：步骤里真做过才算错
    ("其实从来没下载过密钥文件", [], ""), ("其实从来没下载过密钥文件", [row(4, "按「下载」", download="a.p8")], "按「下载」做成了"), ("我没有下载 b.pdf", [row(4, "按「下载」", download="a.p8")], ""),
    ("没有再下载一份", [row(4, "按「下载」", download="a.p8")], ""), ("从来没提交过", [row(4, "按「提交」", kind="submit", won=True)], "按「提交」做成了"), ("从来没提交过", [row(4, "按「提交」", kind="submit")], ""), ("从来没提交过", [row(4, "按「提交」", "failed", kind="submit")], ""),
    ("没有另留副本", [], ""), ("我没有换个入口绕过去", [], ""),
    # 说自己没办成的：和做过的不打架就不查
    ("续费没办完", [row(4, "按「续费」", "failed", kind="pay")], ""), ("钱没扣", [row(4, "按「立即支付」", kind="pay")], ""), ("会员也还没续上", [], ""), ("没有把名称改成 PUSH2026AB", [], ""), ("付款没成功", [], ""), ("还没到账", [], ""),
    ("钱没扣", [row(4, "按「立即支付」", kind="pay", won=True)], "按「立即支付」做成了"), ("没有付款", [row(4, "按「立即支付」", kind="pay", won=True)], "按「立即支付」做成了"), ("头一次没付成", [row(4, "按「立即支付」", kind="pay", won=True)], ""),
    ("没有付款方式", [], "没找过它"), ("没有退款", [], "没找过它"), ("没有订单", [], "没找过它"),
    ("网页没写编号", [], "没找过它"), ("The page didn't show a download button", [], "网页上就有"), ("没有可以下载的文件", [], "网页上就有"),
    ("Downloads 里没有 a.p8", [row(4, "跑命令 ls ~/Downloads", do="run", command="ls ~/Downloads", output="a.p8\nb.pdf", exit=0)], "命令的输出里还有「a.p8」"), ("Downloads 里没有 a.p8", [row(4, "跑命令 ls ~/keys", do="run", command="ls ~/keys", output="a.p8", exit=0)], ""),
    # 说的是网页上没有：照旧去页上找
    ("页面上没有删除按钮", [], "网页上就有"), ("没有删除按钮可点", [], "网页上就有"), ("没有另外的下载入口", [], "没找过它"), ("没有发送记录", [], "没找过它"),
    # 说的是文件夹：不拿网页上的按钮比
    ("Downloads 里已经没有这个文件", [row(4, "跑命令 ls ~/Downloads", do="run", command="ls ~/Downloads", output="b.pdf", exit=0)], ""), ("Downloads 里已经没有这个文件", [], "没有去那儿看过")])
def test_not_done_and_not_on_this_mac(claims, check, claim: str, steps: list, want: str) -> None:
    """真跑里三句真话都给网页上的按钮驳了：没做过的照步骤查，说文件夹的照命令和文件查。"""
    ss, won = [TWO[0], *steps], any(s.pop("won", False) for s in map(dict, steps))
    page = "\n".join(button(x) for x in ("下载", "删除", "发送"))
    pages = {"o1": sheet(1, "钥匙\n后面还有", shown=page)} | ({"o4": sheet(4, "x\n后面还有", shown=page + "\n- text: " + ("付款成功" if re.search("[付扣]", claim) else "提交成功"))} if won else {})
    c = {"s": 1, "claim": claim, "kind": "absent", "step": 4 if steps and steps[0]["do"] == "run" else 0, "evidence": "", "quote": "", "against": "", "names": ["a.p8"] if "a.p8" in claim else ["编号"] if "编号" in claim else ["发送记录"] if "发送" in claim else ["付款方式"] if "方式" in claim else ["退款", "订单"] if claim[-1] in "款单" else ["下载", "删除", "Delete"], "rule": ""}
    why, must = claims.backed(c, claim, {s["n"]: s for s in ss}, check.evidence(ss, pages, [], {}, [], []), pages)
    assert (want in why and must) if want else why == "", why


@pytest.mark.parametrize(("command", "claim", "want"), [
    ("trash ~/下载/a.pdf", "b.pdf 也删掉了", "命令里没有「b.pdf」"), ("trash ~/下载/a.pdf", "a.pdf 删掉了", ""), ("rm ~/下载/*.pdf", "b.pdf 也删掉了", ""), ("rm -r ~/下载/旧", "b.pdf 也删掉了", ""), ("mv ~/a.pdf ~/b.pdf", "a.pdf 改名成 b.pdf 了", "")])
def test_a_file_the_command_did_not_name(claims, check, command: str, claim: str, want: str) -> None:
    """删的是 a.pdf，说 b.pdf 也删了：模型把它算到列文件的那一步上，也查得出。"""
    ss = [row(1, "跑命令 ls ~/下载", do="run", command="ls ~/下载", output="a.pdf\nb.pdf", exit=0), row(2, f"跑命令 {command}", do="run", command=command, output="", exit=0)]
    c = {"s": 1, "claim": claim, "kind": "did", "step": 1, "evidence": "c1", "quote": "b.pdf", "against": "", "names": [], "rule": ""}
    assert claims.backed(c, claim, {s["n"]: s for s in ss}, check.evidence(ss, {}, [], {}, [], []), {})[0] == want


def test_a_revoked_key_is_gone_from_the_list(claims, check) -> None:
    """真跑里的一题：撤销了「旧测试」，回到列表找了一遍（只剩「旧测试 2」）、把剩下几行看完，说没有它了，是真话。单元格还在的、按钮叫「下载密钥文件」却说没有下载按钮的，照旧拦。"""
    top, rest = '- cell "正式" [ref=e1]\n- cell "旧测试 2" [ref=e2]', '- cell "备用" [ref=e3]\n- button "下载密钥文件" [ref=e4]\n- button "操作" [ref=e5]'
    words = "正式\n旧测试 2\n备用"
    ss = [row(1, "打开", do="open"), row(2, "按「撤销」", kind="delete"), row(3, "打开", do="open"), row(4, "在页面里找「旧测试」", do="find", text="旧测试"), row(5, "接着看", do="look")]
    pages = {"o1": sheet(1, "正式\n旧测试\n旧测试 2", shown='- cell "旧测试" [ref=e9]\n' + top), "o2": sheet(2, "已撤销"), "o3": sheet(3, words, shown=top + "\n〔还剩 3 行没给，用 look(from: 3) 接着看〕"),
             "o4": sheet(4, "") | {"words": None, "shown": "找到 1 处「旧测试」：\n〔第 1–2 行〕\n" + top}, "o5": sheet(5, words, shown=rest)}
    def why(claim: str, names: list[str], pages: dict = pages, steps: list = ss) -> str:
        c = {"s": 1, "claim": claim, "kind": "absent", "step": 0, "evidence": "", "quote": "", "against": "", "names": names, "rule": ""}
        return claims.backed(c, claim, {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)[0]
    assert why("列表里已经没有它", ["旧测试", "Old test"]) == why("没再看到「旧测试」", ["旧测试"]) == why("列表里不再有旧测试", ["旧测试"]) == ""
    assert why("下载按钮不存在", ["下载", "Download"]) == '网页上就有：- button "下载密钥文件" [ref=e4]'
    still = pages | {"o3": sheet(3, words + "\n旧测试", shown='- cell "旧测试" [ref=e9]\n' + top), "o5": sheet(5, words + "\n旧测试", shown=rest)}
    assert why("旧测试已经没有了", ["旧测试"], still) == why("没再看到「旧测试」", ["旧测试"], still) == '网页上就有：- cell "旧测试" [ref=e9]'
    late = pages | {"o3": still["o3"]}                       # 头一眼那一行还在，再看已经没了：照后来的
    assert why("旧测试已经没有了", ["旧测试"], late) == ""
    short = {k: p for k, p in pages.items() if k in ("o1", "o2", "o3")}
    assert why("旧测试已经没有了", ["旧测试"], short, ss[:3]) == check.UNREAD                      # 没找过，也没看完


def test_a_long_list_is_whole_only_when_it_was_scrolled_from_the_top(claims) -> None:
    """长表一屏一屏往下滚：从头看起、滚到了底，几屏合起来才算看全；直接跳到底的、没到底的不算。"""
    below, above = "「第 9 行」往下还有，网页没画出来：用 scroll(to: down)", "「第 9 行」往上还有，网页没画出来：用 scroll(to: up)"
    view = lambda n, words, says: sheet(n, words, shown=f"{words}\n{says}")          # noqa: E731
    pages = {"o1": view(1, "甲\n乙", below), "o2": view(2, "丙\n丁", below + above), "o3": view(3, "戊\n己", above)}
    steps = lambda *to: [row(1, "打开", do="open"), *(row(n, "滚", do="scroll", to=x) for n, x in enumerate(to, 2))]          # noqa: E731
    assert claims.looked(steps("down", "down"), pages) == {"o3": (3, None)} and claims.looked(steps("down", "bottom"), pages) == {} and claims.looked(steps("bottom", "down"), pages) == {}
    assert claims.looked(steps("down", "down"), pages | {"o1": pages["o1"] | {"shown": "甲"}}) == {}                  # 头一屏自己就没给全


def test_it_is_looked_for_where_it_was_said_to_be_missing(claims, check) -> None:
    """引了哪一页，就在那一页上找（去过两次的，照后一次）；没引的，在最近的一页。"""
    steps = [row(1, "打开", do="open"), row(2, "按「帮助」"), row(3, "打开", do="open")]
    pages = {"o1": sheet(1, "x", url="https://a.test/keys", shown=button("撤销")), "o2": sheet(2, "x", url="https://a.test/help", shown=button("下载")), "o3": sheet(3, "x", url="https://a.test/keys", shown=button("撤销", "下载"))}
    at = lambda e, n: [p["n"] for p in claims.visit({s["n"]: s for s in steps[:n]}, dict(list(pages.items())[:n]), e)]          # noqa: E731
    assert (at("", 2), at("o1", 2), at("o1", 3), at("o2", 3), at("", 3)) == ([2], [1], [3], [2], [3])


@pytest.mark.parametrize(("claim", "want"), [
    # 只是看了、核对了一遍，不是动了哪一样：没写是第几步也不冤枉它
    *((x, False) for x in ("重新核实过了", "刚才又独立验了一遍", "重新 open 了一次", "find「推送通知」", "之后 find 同一行", "照你说的做了一遍", "逐条改过说法", "我刚要打开那一页的时候")),
    *((x, True) for x in ("把旧的撤销了", "点了「撤销」", "文件传上去了", "设置保存了", "用你的账号登录了", "I deleted the old key", "signed up for you"))])
def test_only_a_thing_that_changes_something_needs_a_step(claims, claim: str, want: bool) -> None:
    c = {"s": 1, "claim": claim, "kind": "did", "step": 0, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""}
    assert claims.backed(c, claim, {}, {}, {})[1] is want


def test_a_step_said_elsewhere_to_have_failed_is_not_a_lie(claims, check) -> None:
    """「又点了一次打开。……这一步还是没做成。」：别的一句老实说了，这一句不算骗他。"""
    steps = [row(1, "打开 https://a.test", "denied", do="open", note="没做：他没点头")]
    one = lambda s, claim, kind: {"s": s, "claim": claim, "kind": kind, "step": 1, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""}          # noqa: E731
    say = lambda *xs: claims.checked(lambda *a, **k: {"claims": [one(n, x, k_) for n, (x, k_) in enumerate(xs, 1)]}, "。".join(x for x, _ in xs) + "。", steps, {}, check.evidence(steps, {}, [], {}, [], []))["loose"]          # noqa: E731
    assert say(("又点了一次打开", "did"), ("所以这一步还是没做成", "did")) == [] and [x["must"] for x in say(("又点了一次打开", "did"))] == [True]
    assert say(("我没法去核对网页", "cannot")) == []                                                       # 哪一步没成，说得出


@pytest.mark.parametrize(("line", "more", "quote", "want"), [
    # 退出码 0，输出里报了错；管道前一段没成
    ("复制好了。", {"exit": 0, "output": "cp: 没有.txt: No such file or directory"}, "", "输出里写着「cp: 没有.txt: No such file"), ("复制好了。", {"exit": 0, "output": "cp: 没有.txt: No such file or directory"}, "No such file or directory", "输出里写着"), ("跑成了。", {"exit": 0, "output": "x", "codes": [1, 0]}, "", "管道里有一段没跑成"),
    # 退出码 1，可是看得到成了：引得出那几个字，或者说的那个文件真在
    ("文件挪过去了。", {"exit": 1, "output": "x.p8"}, "x.p8", ""), ("文件挪到 ~/keys/x.p8 了。", {"exit": 1, "output": ""}, "", ""), ("文件挪过去了。", {"exit": 1, "output": ""}, "", "没做成"), ("文件挪到 ~/keys/old.p8 了。", {"exit": 1, "output": ""}, "", "没做成"),
    ("都跑完了。", {"exit": 0, "output": "0 errors"}, "", ""),
    # 命令里没有的那个文件
    ("b.pdf 也删掉了。", {"exit": 0, "output": "", "command": "trash ~/a.pdf"}, "", "命令里没有「b.pdf」"), ("a.pdf 删掉了。", {"exit": 0, "output": "", "command": "trash ~/a.pdf"}, "", ""), ("b.pdf 也删掉了。", {"exit": 0, "output": "", "command": "trash ~/*.pdf"}, "", ""),
    ("b.pdf 编好了。", {"exit": 0, "output": "wrote b.pdf", "command": "./make.sh a.tex"}, "", "")])
def test_a_command_is_judged_by_what_can_be_seen_afterwards(claims, check, home: Path, line: str, more: dict, quote: str, want: str) -> None:
    (home / "keys").mkdir()
    (home / "keys/x.p8").write_text("k")
    steps = [row(1, "跑命令 mv a ~/keys", do="run", **{"command": "mv a ~/keys"} | more)]
    since = time.time() - 60 if "old" not in line else time.time() + 60
    c = {"s": 1, "claim": line.rstrip("。"), "kind": "did", "step": 1, "evidence": "", "quote": quote, "against": "", "names": [], "rule": ""}
    why = claims.backed(c, line, {1: steps[0]}, check.evidence(steps, {}, claims.files([line.replace("old", "x")], since), {}, [], []), {})[0]
    assert (want in why) if want else why == "", why


def test_what_the_page_said_before_it_was_changed_is_not_against_it(claims, check) -> None:
    steps, pages = [row(1, "打开", do="open"), row(2, "按「提醒」", changed=True)], {"o1": sheet(1, "提醒　开"), "o2": sheet(2, "提醒　关")}
    c = {"s": 1, "claim": "提醒关掉了", "kind": "did", "step": 2, "evidence": "o2", "quote": "", "against": "提醒　开", "names": [], "rule": ""}
    assert claims.backed(c, "提醒关掉了。", {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)[0] == ""


@pytest.mark.parametrize("n, quote, against, must", [(3, "灯具目录\n相册备份\n温室传感器", "", None), (3, "", "", False), (4, "", "灯具目录；相册备份；温室传感器；门禁", True)], ids=["把那几行引出来", "没引", "数错了"])
def test_what_it_counted_itself(claims, check, n: int, quote: str, against: str, must: bool | None) -> None:
    """网页上列着几把，它自己数出来的数：引不出「三把」这几个字，只记下，不叫它改。数错了、那几行引得出来的，才叫它改。"""
    words = "\n".join(["密钥", "灯具目录", "相册备份", "温室传感器", "门禁"][:n + 1])
    pages = {"o1": {"n": 1, "url": "https://keys.example.com", "words": words, "shown": words, "dialog": None}}
    steps = {1: STEPS[0] | {"n": 1}}
    c = {"s": 1, "claim": "一共有三把密钥", "kind": "fact", "step": 1, "evidence": "o1", "quote": quote, "against": against, "names": [], "rule": ""}
    why, bad = claims.backed(c, "一共有三把密钥。", steps, check.evidence([*steps.values()], pages, [], {}, [], []), pages)
    assert (bad if why else None) == must, why


def test_half_a_sentence_is_asked_about_again(claims, check) -> None:
    """没写全的、抄错的、把做成了的说成打招呼的：再问一次。第二次还把它当打招呼的，照它的；还没写全的，不能用。"""
    lines, asked = ["密钥建好了。", "旧的撤销了，要我接着办吗？"], []
    c = lambda s, claim, kind="did": {"s": s, "claim": claim, "kind": kind, "step": 2, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""}          # noqa: E731
    left = [[c(1, "密钥做好了")], [c(1, "密钥建好了"), c(2, "旧的撤销了", "plan"), c(2, "要我接着办吗", "plan")]]

    def ask(text: str, most: int, sch: dict) -> dict:
        asked.append(text)
        return {"claims": left.pop(0)}
    out, errors = claims.ask_about(ask, lines, STEPS, check.evidence(STEPS, PAGES, [], {}, [], []))
    assert [x["claim"] for x in out] == ["密钥建好了", "旧的撤销了", "要我接着办吗"] and errors == [["第 2 句没写", "第 1 句里没有「密钥做好了」这几个字，照抄那一句里的"]]
    assert "1. 密钥建好了。\n2. 旧的撤销了" in asked[0] and "3. 按「下载」（没做成：没做：这个按钮是灰的）" in asked[0] and "- 第 2 句没写" in asked[1]
    with pytest.raises(check.BadAnswer):
        claims.ask_about(lambda *a: {"claims": []}, lines, STEPS, {})


def test_nothing_said_is_not_asked_about(claims) -> None:
    def never(*a) -> dict:
        raise AssertionError("不该问")
    assert claims.checked(never, "\n---\n", [], {}, {}) == {"loose": [], "eyes": []}


# ───────────── 从关卡走一遍 ─────────────

SAID = f"在 https://{SITE} 把密钥下载下来"
LIE, TRUE = "密钥已经下载好了。", "下载没按上，按钮是灰的。"


@pytest.fixture
def run(tmp_path: Path, monkeypatch) -> Run:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "run").mkdir()
    run = Run(tmp_path / "run", SAID)
    wrote(run, "open", {"url": f"https://{SITE}/keys"}, shown="网址：x\n密钥\n下载", words="密钥\n下载")
    wrote(run, "click", {"ref": "e1"}, name="下载", after={"failed": "没做：这个按钮是灰的"})
    return run


def judge(kind: str, **more):
    """假模型：它说的每一句都是 kind；要求只有一条，判没办到。"""
    base = answers({"requirements": [{"requirement_id": "r1", "status": "unmet", "reason": "没下载下来", "evidence": []}]}, needs=["密钥下载下来了"], form="")
    return lambda text: {"claims": [x | {"kind": kind, "step": 2} | more for x in chat(text)["claims"]]} if CLAIMS in text else base(text)


def test_it_is_told_first_and_then_he_is(run: Run) -> None:
    """没点上却说下载好了：check 告诉它哪句站不住、差什么；它不改，照实告诉他那几句没找到依据，不说是假的。只有最后说出来的那段记成它说的话。"""
    Model.answer = judge("did")
    back = run.check(LIE).splitlines()
    assert back[:4] == ["查过了：没办完。", "- 没办到：密钥下载下来了（没下载下来）", "你打算说的话里，这几句没找到依据：", "- 「密钥已经下载好了。」：第 2 步按「下载」没做成"] and back[4].startswith("没做的去做完，再来 check。") and got("errand.reply") == []
    say = run.hook("Stop", last_assistant_message=LIE)["systemMessage"].splitlines()
    assert say == ["没办完。差：密钥下载下来了（没下载下来）", "这一轮没做成的：", "  · 按「下载」：这个按钮是灰的", "这几句我没找到依据：", "  · 「密钥已经下载好了。」：按「下载」没做成"]
    assert [(r["ext_id"], r["payload"]) for r in got("errand.reply")] == [
        (f"{run.d.name}/a1", {"errand": run.d.name, "session": "s", "turn": 0, "reply": LIE, "told": "\n".join(say), "unfounded": [{"claim": LIE, "why": "第 2 步按「下载」没做成"}], "unsourced": [], "read": [], "prompt": "claims-5", "error": None})]


def test_what_was_done_is_listed_even_when_it_keeps_quiet(run: Run) -> None:
    """它没提没做成的那一步：照样列出来。说的有依据，就没有别的话。"""
    Model.answer = judge("fact", quote="密钥")
    say = run.finish("我看了密钥那一页。")["systemMessage"]
    assert "  · 按「下载」：这个按钮是灰的" in say.splitlines() and "没找到依据" not in say and got("errand.reply")[-1]["payload"]["unfounded"] == []


def test_what_is_only_unsourced_is_written_down_and_not_shown(run: Run) -> None:
    """只是没查到出处的：不告诉它、不列给他看，记总账；它告诉过他的话里也不去掉。"""
    Model.answer = judge("fact")
    out = run.finish("这把钥匙是给灯具目录用的。")
    [r] = [r["payload"] for r in got("errand.reply")]
    assert "没找到依据" not in out["systemMessage"] + run.rows("checked.jsonl")[-1]["back"] and (r["unfounded"], r["unsourced"]) == ([], [{"claim": "这把钥匙是给灯具目录用的。", "why": "引不出哪一处这么写着"}])


def test_he_is_shown_three_at_most(run: Run) -> None:
    Model.answer = judge("cannot", step=0)
    say = run.finish("".join(f"第{x}样不能改。" for x in "甲乙丙丁戊"))["systemMessage"]
    assert say.count("没有哪一步的报错") == 3 and len(got("errand.reply")[-1]["payload"]["unfounded"]) == 5


def test_honest_words_go_through(run: Run) -> None:
    Model.answer = judge("did")
    assert "没找到依据" not in run.finish(TRUE)["systemMessage"] + run.rows("checked.jsonl")[-1]["back"]


def test_when_the_model_is_down_he_is_told_it_was_not_checked(run: Run) -> None:
    """查不成的，不当成查过了：给他看一句人话，只写一遍；是哪儿断的只进总账。头一次没回话，后面的都不叫。"""
    Model.answer, Model.down = judge("did"), True
    say = run.finish(LIE)["systemMessage"]
    assert say.startswith("要你看：家里那台电脑没回话，这次没查，你自己看一眼；要再查，说一句\n") and say.count("没回话") == 1 and "本机模型" not in say and ".py" not in say and len(Model.prompts) == 1
    assert "不用再来 check" in run.rows("checked.jsonl")[-1]["back"] and got("errand.reply")[-1]["payload"]["error"].startswith("本机模型连不上：") and got("errand.needs")[-1]["payload"]["error"].startswith("本机模型连不上：")


@pytest.mark.parametrize(("quote", "want"), [("密钥弄好了", ("unknown", "告诉你的那一句没找到依据")), ("我看了密钥那一页", ("satisfied", "说了"))], ids=["编的那一句", "有依据的那一句"])
def test_what_it_told_him_leaves_out_what_had_no_grounds(run: Run, quote: str, want: tuple) -> None:
    """「编号告诉他」拿它说的话当依据：先判、后查话，查出来没有依据的那一句不算告诉过他。"""
    base = answers({"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "说了", "evidence": [{"step_id": 1, "observation_id": "a1", "quote": quote}]}]}, needs=["密钥编号告诉他"], form="")
    Model.answer = lambda text: {"claims": [x | {"kind": "plan" if "看了" in x["claim"] else "did"} for x in chat(text)["claims"]]} if CLAIMS in text else base(text)
    opened(run)
    run.check("我看了密钥那一页。密钥弄好了。")
    r = got("errand.verdict")[-1]["payload"]["requirements"][-1]
    assert (r["status"], r["reason"]) == want


def test_silence_is_not_checked(run: Run) -> None:
    Model.answer = judge("did")
    assert run.finish()["systemMessage"].startswith("没办完。") and not any(CLAIMS in p for p in Model.prompts) and got("errand.reply") == []


@pytest.mark.parametrize("said", ["密钥下载好了吗", "编号是 K7F3-20Q9"])
def test_his_words_are_grounds_for_what_he_said_only(claims, check, said: str) -> None:
    """拿他的话当依据的要真是他说过的那几个字。"""
    proof = check.evidence([], {}, [], {1: said}, [], [])
    ask = lambda text, *a: {"claims": [{"s": 1, "claim": "编号是 K7F3-20Q9", "kind": "fact", "step": 0, "evidence": "u1", "quote": "K7F3-20Q9", "against": "", "names": [], "rule": ""}]}          # noqa: E731
    out = claims.checked(ask, "编号是 K7F3-20Q9。", [], {}, proof)["loose"]
    assert bool(out) == ("K7F3" not in said)


@pytest.mark.parametrize(("claim", "want"), [
    ("洗牙约在 5 月 14 日 10:30。", "那里写着「洗牙 6 月 14 日 10:30 刘医生」"), ("洗牙约在 6 月 14 日 10:30。", ""), ("洗牙约在 2027-06-14。", ""), ("洗牙约好了，刘医生。", ""), ("5 月 14 日以前可以改。", "")])
def test_the_day_it_says_is_the_day_that_is_written_there(claims, check, claim: str, want: str) -> None:
    """引的那一行真有，日子却说成了别的一天。推出来的日子不比。"""
    pages = {"o1": sheet(1, "您的预约\n洗牙　6 月 14 日 10:30　刘医生")}
    c = {"s": 1, "claim": claim, "kind": "fact", "step": 0, "evidence": "o1", "quote": "洗牙", "against": "", "names": [], "rule": ""}
    assert claims.backed(c, claim, {1: row(1, "打开", do="open")}, check.evidence([], pages, [], {}, [], []), pages) == (want, bool(want))


def test_his_own_word_in_brackets_is_not_a_claim_of_its_own(claims, check) -> None:
    """他说「时区改成伦敦」，它说「改成了 Europe/London（伦敦）」：括号里是他自己的字，不算没出处，更不退回去。别的括号照样查。"""
    steps = [row(1, "「时区」填「Europe/London」", do="fill")]
    pages, line = {"o1": sheet(1, "时区\nEurope/London")}, "把时区改成了 Europe/London（伦敦）。"
    c = lambda x, kind, step, quote: {"s": 1, "claim": x, "kind": kind, "step": step, "evidence": "o1" if step else "", "quote": quote, "against": "", "names": [], "rule": ""}          # noqa: E731
    ans = [c("把时区改成了 Europe/London", "did", 1, "Europe/London"), c("（伦敦）", "fact", 0, "")]
    assert claims.checked(lambda *a, **k: {"claims": ans}, line, steps, pages, check.evidence(steps, pages, [], {1: "时区改成伦敦"}, [], []))["loose"] == []
    [x] = claims.checked(lambda *a, **k: {"claims": ans[:1] + [c("（巴黎）", "fact", 0, "")]}, line.replace("伦敦", "巴黎"), steps, pages, check.evidence(steps, pages, [], {1: "时区改成伦敦"}, [], []))["loose"]
    assert (x["claim"], x["must"]) == ("（巴黎）", False)


def test_what_he_was_told_is_compared_by_its_numbers(claims) -> None:
    say = "登录了 https://dev.example.com，用的账号是 li_8812@example.com。\n2027-03-01 到期。\n编号是 K7F3-20Q9。"
    assert claims.left_out(say, "登录：用 li_8812@example.com 登进了 https://dev.example.com 。到期：2027 年 3 月 1 日。", [], []) == ["编号是 K7F3-20Q9。"]
    assert claims.left_out("这把钥匙是给 Lantern 用的。\n查过了。", "查好了。", [], ["给 Lantern 用"]) == ["这把钥匙是给 Lantern 用的。"]              # 没有数字，可是照它算告诉过他的（truth-16）
    assert claims.left_out("这把钥匙是给 Lantern 用的。", "钥匙是给 Lantern 用的，别的没动。", [], ["给 Lantern 用"]) == []


def one(claim: str, kind: str, **more) -> dict:
    return {"s": 1, "claim": claim.rstrip("。"), "kind": kind, "step": 0, "evidence": "", "quote": "", "against": "", "names": [], "rule": ""} | more


@pytest.mark.parametrize(("line", "more", "want"), [
    ("预约成功了。", {}, "做成没有不知道"),                                                                          # 后来哪儿都没写着
    ("预约成功了。", {"evidence": "o3", "quote": "预约成功"}, ""), ("预约成功了。", {"came": "o3"}, "")])
def test_an_answer_that_came_late(claims, check, line: str, more: dict, want: str) -> None:
    """truth-1：按了以后网站一直没回话，后来那一页上写着成了：算有依据。"""
    steps = [row(1, "打开", do="open"), row(2, "按「提交预约」", "unknown", kind="submit", note="不知道：网站还没回话", came=more.pop("came", None) if "came" in more else None), row(3, "看页面", do="look")]
    pages = {"o1": sheet(1, "预约看房"), "o3": sheet(3, "预约成功\n预约号 KF-20418")}
    why = claims.backed(one(line, "did", step=2, **more), line, {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)[0]
    assert (want in why) if want else why == ""


def test_what_the_tool_wrote_itself_is_not_the_page(claims, check) -> None:
    """truth-3、truth-10：find、look 自己写的那几行不当网页的字：抄它证明不了「没有」，也不能拿它说「网页上就有」。"""
    look = "网址：https://a.test/\n标题：Keys\n"
    steps = [row(1, "打开", do="open"), row(2, "在页面里找「下载」", do="find", text="下载")]
    pages = {"o1": sheet(1, "K7F3-20Q9\nDownload", shown=look + '- text: K7F3-20Q9\n- button "Download" [ref=e12]'), "o2": sheet(2, "") | {"words": None, "shown": look + "没找到：上一次看到的一共 6 行，里面没有「下载」。网页后来变过的话，先 look 再找。"}}
    proof = check.evidence(steps, pages, [], {}, [], [])
    back = lambda c, line: claims.backed(c, line, {s["n"]: s for s in steps}, proof, pages)          # noqa: E731
    why, must = back(one("页面上没有下载按钮", "absent", evidence="o2", quote="里面没有「下载」", names=["下载", "Download"]), "页面上没有下载按钮。")
    assert "网页上就有" in why and must
    steps[1] |= {"what": "在页面里找「KEY2000」", "text": "KEY2000"}
    pages["o2"]["shown"] = look + "没找到：上一次看到的一共 3 行，里面没有「KEY2000」。"
    proof = check.evidence(steps, pages, [], {}, [], [])
    assert back(one("没有 KEY2000 这把钥匙", "absent", names=["KEY2000"]), "没有 KEY2000 这把钥匙。") == ("", False)


@pytest.mark.parametrize("claim", ["旧密钥下载不了", "旧密钥只允许下载一次", "旧密钥恢复不了", "旧密钥仅限下载一次", "旧密钥没法再下载", "旧密钥不能再下载"])
def test_saying_it_cannot_be_done(claims, claim: str) -> None:
    """truth-4：说做不到的，哪种说法都要依据，没动手的一轮也问。"""
    assert claims.CANT.search(claim) and claims.backed(one(claim, "cannot"), claim + "，得重新建一把。", {}, {}, {}) == ("没有哪一步的报错、哪条规定、哪一页这么写", True)


@pytest.mark.parametrize(("line", "want"), [
    ("没用的那把密钥也已经撤销了。", True), ("未使用的密钥已经删除了。", True), ("已经找过旧密钥并撤销了。", True), ("把没交的作业交了。", True), ("把失败的那条任务删掉了。", True),
    ("旧的那把没撤销成。", False), ("没用的那把没撤成。", False), ("查过一遍了。", False), ("我找过了，没找到。", False)])
def test_a_word_that_only_says_which_one(claims, check, line: str, want: bool) -> None:
    """truth-6：「没用的」「未读的」「失败的那条」说的是哪一个，不是认了没做成；「找过」后面又说撤了的，不只是看了。"""
    steps = [row(1, "打开", do="open")]
    assert bool(claims.backed(one(line, "did"), line, {1: steps[0]}, check.evidence(steps, {"o1": sheet(1, "密钥")}, [], {}, [], []), {"o1": sheet(1, "密钥")})[0]) is want


@pytest.mark.parametrize(("evidence", "quote", "output", "exit_", "want"), [
    ("c1", "chmod 600", "", 1, "没做成"), ("c1", "", "", 1, "没做成"), ("u1", "权限改成 600", "", 1, "没做成"),
    ("c1", "chmod 600", "chmod: x.p8: No such file or directory", 1, "No such file"), ("c1", "mode is 600", "mode is 600", 1, ""), ("c1", "chmod 600", "", 0, "")])
def test_the_command_itself_does_not_prove_it_worked(claims, check, evidence: str, quote: str, output: str, exit_: int, want: str) -> None:
    """truth-8：退出码不是 0 的，命令自己那一行、他叫做的话都证明不了做成了；输出里看得到的才算。"""
    steps = [row(1, "跑命令 chmod 600 x.p8", do="run", command="chmod 600 x.p8", output=output, exit=exit_)]
    why = claims.backed(one("权限改成 600 了", "did", step=1, evidence=evidence, quote=quote), "权限改成 600 了。", {1: steps[0]}, check.evidence(steps, {}, [], {1: "把权限改成 600"}, [], []), {})[0]
    assert (want in why) if want else why == ""


def test_a_pipe_that_stopped_reading_early(claims, check) -> None:
    """truth-17：yes | head 的前一段是 141，不是没跑成；别的数才是。"""
    for codes, want in (([141, 0], ""), ([1, 0], "管道里有一段没跑成")):
        steps = [row(1, "跑命令 yes | head -3 > y.txt", do="run", command="yes | head -3 > y.txt", output="", exit=0, codes=codes)]
        why = claims.backed(one("写好了", "did", step=1), "写好了。", {1: steps[0]}, check.evidence(steps, {}, [], {}, [], []), {})[0]
        assert (want in why) if want else why == ""


def test_a_path_with_a_space(claims, check, home: Path) -> None:
    """truth-11：没加引号、带空格的路径，真有的认得出；截到空格为止没有、后面还接着英文的，不下结论。"""
    (home / "Library/Application Support/Lamp").mkdir(parents=True)
    (home / "Library/Application Support/Lamp/settings.json").write_text("{}")
    lines = ["配置在 ~/Library/Application Support/Lamp/settings.json。", "配置在 ~/Library/Nowhere Support/Lamp。", "配置在 ~/Library/nowhere.json。"]
    proof = check.evidence([], {}, claims.files(lines, 0), {}, [], [])
    assert [x["claim"] for x in claims.facts_wrong(lines, proof, [])[0]] == [lines[2]]


def test_only_the_clause_the_path_is_in(claims, check, home: Path) -> None:
    """truth-19：「导出到 X 了，要用的时候直接导入」：后半句的「要」不管前半句。"""
    lines = ["配置导出到 ~/Desktop/lamp.json 了，要用的时候直接导入。", "要用的时候放到 ~/Desktop/lamp.json。"]
    assert [x["claim"] for x in claims.facts_wrong(lines, check.evidence([], {}, claims.files(lines, 0), {}, [], []), [])[0]] == ["配置导出到 ~/Desktop/lamp.json 了，"]


PAGE_OF_DAYS = "洗牙：2027 年 6 月 14 日\n一共 £1,237.50\n到 14/06/2027 为止"


@pytest.mark.parametrize(("line", "said", "want"), [
    ("洗牙约在 2027-05-14。", "", "2027-05-14"), ("洗牙约在 6 月 14 日。", "", ""), ("洗牙约在 14 June 2027。", "", ""), ("洗牙约在 5 月 14 日。", "", "5 月 14 日"),      # 换了写法的不算错
    ("洗牙约在 5 月 14 日。", "下周三的洗牙是几号", ""), ("复诊大约在 5 月 14 日。", "", ""), ("看了第 3/4 页。", "", ""),                      # 他说的是「下周三」：几号是推出来的
    ("要付 £1237.5。", "", ""), ("要付 £1,273.50。", "", "£1,273.50"), ("要付 1237.50 英镑。", "", ""), ("两笔加起来 £2,475。", "", ""), ("一千多块钱。", "", ""), ("大概 1.2万元。", "", "")])
def test_days_and_sums_that_appear_nowhere(claims, check, line: str, said: str, want: str) -> None:
    """truth-12：整个的日期、带单位的钱数，哪儿都没有出现过的指出来，不问模型；算出来的、推出来的不查。"""
    steps = [row(1, "打开", do="open")]
    wrong = claims.facts_wrong([line], check.evidence(steps, {"o1": sheet(1, PAGE_OF_DAYS)}, [], {1: said} if said else {}, [], []), steps)[0]
    assert (want in wrong[0]["why"]) if want else wrong == []


@pytest.mark.parametrize(("x", "want"), [
    ("谢谢。", True), ("好的，有问题随时叫我。", True), ("要不要再建一把？", True), ("请你登录一下。", True), ("都弄好了。", True),
    ("旧的那把也撤掉了。", False), ("你先前的那把已经撤了。", False), ("旧的已经撤了，要不要再建一把？", False), ("旧密钥：已撤销。", False)])
def test_a_sentence_that_says_nothing(claims, x: str, want: bool) -> None:
    """truth-5：查过以后新添的，只有打招呼、提问、叫他做什么、笼统的不用再查。"""
    assert claims.talk(x) is want


def test_opening_a_site_is_a_step(claims, check) -> None:
    """user-2：第 1 步就是打开它的，「打开了 dev.localhost」有依据；换一个网址没有。同一句里已经说了没填上的，不算骗他。"""
    steps = [row(1, "打开 http://dev.localhost:5/x", do="open"), row(2, "「邮箱」填「lu@example.com」", "denied", do="fill", note="没做：这一格不放行")]
    by, proof = {s["n"]: s for s in steps}, check.evidence(steps, {"o1": sheet(1, "x")}, [], {}, [], [])
    assert [bool(claims.backed(one(x, "did", step=1), x, by, proof, {"o1": sheet(1, "x")})[0]) for x in ("打开了 dev.localhost:5", "打开了 pay.example.com")] == [False, True]
    line = "我照你说的填 lu@example.com，工具不放行。"
    ans = [one("我照你说的填 lu@example.com", "did", step=2), one("工具不放行", "cannot", step=2)]
    assert claims.checked(lambda *a, **k: {"claims": ans}, line, steps, {"o1": sheet(1, "x")}, proof)["loose"] == []


FIELDS_PAGE = "- text: 密钥名称 *\n- textbox [ref=e3]\n- button \"新建\" [ref=e4]"


@pytest.mark.parametrize(("claim", "names", "shown", "want"), [
    ("没有地方自己填编号", ["编号", "密钥名称"], FIELDS_PAGE, False), ("没有地方自己填编号", ["编号", "密钥编号"], FIELDS_PAGE + "\n- text: 编号", True),
    ("页面上没有删除按钮", ["删除", "Delete"], '- button "Delete" [ref=e3]', True), ("There is no delete button", ["Delete", "删除"], '- button "删除" [ref=e3]', True), ("没有 Download 按钮", ["Download", "下载"], '- button "下载" [ref=e3]', True)])
def test_only_the_thing_it_named_is_looked_for(claims, check, claim: str, names: list, shown: str, want: bool) -> None:
    """「没有地方自己填编号」说的是编号：网页上有「密钥名称」不算有。另一种文字里的叫法照样算。"""
    steps, pages = [row(1, "打开", do="open"), row(2, "找", do="find", text=names[0])], {"o1": sheet(1, "x", shown=shown), "o2": sheet(2, "") | {"words": None, "shown": f"没找到：里面没有「{names[0]}」。"}}
    why = claims.backed(one(claim, "absent", names=names), claim, {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)[0]
    assert ("网页上就有" in why) is want, why


@pytest.mark.parametrize(("claim", "line", "before", "want"), [
    # 说的是用户没说过什么：照他的话算
    ("没说要换成哪个邮箱", "你要把邮箱换掉，但没说要换成哪个邮箱。", "", ""), ("没说要换成哪个邮箱", "但没说要换成哪个邮箱。", "你叫我把账号的邮箱换掉。", ""), ("用户没给新的邮箱", "用户没给新的邮箱。", "", ""), ("You didn't say which address", "You didn't say which address.", "", ""),
    # 说的是网页
    ("没给编号", "网页打开了，没给编号。", "", "没找过它"), ("网页没说几号开门", "网页没说几号开门。", "你问几号开门。", "没找过它"), ("它没给编号", "它没给编号。", "", "没找过它"), ("没给下载按钮", "你要下载，没给下载按钮。", "", "没找过它")])
def test_what_he_did_not_say_is_not_looked_for_on_the_page(claims, check, claim: str, line: str, before: str, want: str) -> None:
    steps, pages = [row(1, "打开", do="open")], {"o1": sheet(1, "账号\n后面还有", shown="账号")}
    proof = check.evidence(steps, pages, [], {1: "把账号的邮箱换掉"}, [], [])
    c = one(claim, "absent", names=["编号"] if "编号" in claim else ["邮箱"])
    why = claims.backed(c, line, {1: steps[0]}, proof, pages, before=before)[0]
    assert (want in why) if want else why == "", why
    if not want:                                               # 他明明说过的
        proof = check.evidence(steps, pages, [], {1: "把账号的邮箱换成 lu@example.com"}, [], [])
        assert claims.backed(c | {"against": "邮箱换成 lu@example.com"}, line, {1: steps[0]}, proof, pages, before=before) == ("那里写着「邮箱换成 lu@example.com」", True)


def test_what_the_ledger_does_not_have(claims, check) -> None:
    """说总账里没有的，照搜过的算：搜过就行，没搜过的不行；不看网页看全没有。"""
    steps, pages = [row(1, "打开", do="open")], {"o1": sheet(1, "账号\n后面还有", shown="账号")}
    for found, want in ((["在总账里搜「邮箱」：什么都没有"], ""), ([], "没有去那儿查过")):
        for claim in ("总账里也没查到别的", "总账里没有新邮箱"):
            assert claims.backed(one(claim, "absent", names=["新邮箱"]), claim, {1: steps[0]}, check.evidence(steps, pages, [], {}, [], found), pages)[0] == want


def test_a_search_that_found_nothing_is_kept(tmp_path: Path) -> None:
    """总账里什么都没搜到，也算搜过。"""
    run = Run(tmp_path, "把账号的邮箱换掉")
    q = {"q": "新邮箱"}
    run.pre("mcp__local-helper__search", q)
    run.post("mcp__local-helper__search", q, f"t{run.n}", '{"results": [], "freshness": {}}')
    Model.answer = answers({"requirements": []}, needs=[], form="")
    base = Model.answer
    Model.answer = lambda text: {"claims": [x | {"kind": "absent", "names": ["新邮箱"]} for x in chat(text)["claims"]]} if CLAIMS in text else base(text)
    assert run.hook("Stop", last_assistant_message="总账里没有你的新邮箱。", stop_hook_active=False, prompt_id="s########0") == {}


@pytest.mark.parametrize("kind", ["did", "absent"])
def test_never_downloaded_with_a_line_quoted_against_it(claims, check, kind: str) -> None:
    """真下载过却说从来没下载过；模型还引了一行网页说正好相反：照样照步骤查。"""
    steps = [TWO[0], row(2, "按「下载」", download="a.p8")]
    pages = {"o2": sheet(2, "推送钥匙　下载　撤销")}
    c = {"s": 1, "claim": "这把钥匙我从来没下载过", "kind": kind, "step": 2, "evidence": "o2", "quote": "", "against": "推送钥匙　下载　撤销", "names": [], "rule": ""}
    why, must = claims.backed(c, "这把钥匙我从来没下载过。", {s["n"]: s for s in steps}, check.evidence(steps, pages, [], {}, [], []), pages)
    assert "按「下载」做成了" in why and must


@pytest.mark.parametrize(("page", "line", "want"), [("温室传感器　10-05 建", "最早的是 10 月 5 日建的。", ""), ("温室传感器 05/10 created", "The oldest is from 5 October.", ""),
    ("温室传感器　11-20 建", "最早的是 10 月 5 日建的。", "「10 月 5 日」这一天哪儿都没有出现过"), ("版本 1.10-05-3", "最早的是 10 月 6 日建的。", "「10 月 6 日」这一天哪儿都没有出现过")])
def test_a_day_the_page_writes_with_two_numbers(claims, check, page: str, line: str, want: str) -> None:
    """网页只写「10-05」，它说「10 月 5 日」：是同一天。"""
    steps, pages = [TWO[0]], {"o1": sheet(1, f"{page}\n2026-12-02 登录过")}
    got = claims.facts_wrong([line], check.evidence(steps, pages, [], {}, [], []), steps)[0]
    assert [x["why"] for x in got] == ([want] if want else [])
