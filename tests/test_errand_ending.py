"""./do 一轮末尾：它先叫 check 查，再说最后那段话（gate.py 的 checking、ending、split_early）。Stop 只写现成的，不等模型。
关卡当钩子跑，总账是假收件口，本机模型是假的。数据全是编的；不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_errand import ERRAND, NODE, SITE, Model, Run, empty, home, inbox  # noqa: F401
from test_errand_check import ASK, CLAIMS, SPLIT, answers, chat, got, wrote

SAID = f"在 https://{SITE} 把密钥建好，编号告诉我"
MADE = {"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "建好了", "evidence": [{"step_id": 2, "observation_id": "o2", "quote": "密钥已建好"}]}]}
MISSING = {"requirements": [{"requirement_id": "r1", "status": "unmet", "reason": "还没建", "evidence": []}]}


@pytest.fixture
def run(tmp_path: Path, monkeypatch) -> Run:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "run").mkdir()
    Model.answer = answers(MADE, needs=["密钥建好了"], form="")
    run = Run(tmp_path / "run", SAID)
    wrote(run, "open", {"url": f"https://{SITE}/keys"}, shown="网址：x\n密钥\n新建", words="密钥\n新建")
    return run


def make(run: Run, **more) -> None:
    """按了「新建」，网页写着建好了。"""
    wrote(run, "click", {"ref": "e1"}, name="新建", done={"changed": True}, shown="网址：x\n密钥已建好", words="密钥已建好", **more)


def tool(run: Run, home: Path, say: str) -> dict:  # noqa: F811
    """真的 browser.mjs 里的 check：关卡放行以后，模型叫它一次。"""
    run.pre("check", {"say": say})
    p = subprocess.Popen([NODE, "browser.mjs"], cwd=ERRAND, env={**run.env, "HOME": str(home)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    for m in ({"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}, {"id": 1, "method": "tools/call", "params": {"name": "check", "arguments": run.given}}):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        p.stdin.flush()
        r = json.loads(p.stdout.readline())["result"]
    p.stdin.close()
    assert p.wait(10) == 0
    return r


def claims_of():
    sys.path.insert(0, str(ERRAND))
    import claims
    return claims


def stop(run: Run, say: str = "建好了。", again: bool = False, turn: int = 0) -> dict:
    return run.hook("Stop", last_assistant_message=say, stop_hook_active=again, prompt_id=f"s########{turn}")


def says(run: Run, words: str, turn: int) -> None:
    run.hook("UserPromptSubmit", prompt=words, submitted_prompt=words, prompt_id=f"s########{turn}")


def test_it_has_to_check_before_the_last_words(run: Run) -> None:
    """动过手没查的：退回去一次；还是不查，照记录写做了什么，说没查，不说办完了。一次模型都不叫。"""
    make(run)
    out = stop(run)
    assert out["decision"] == "block" and "check" in out["reason"] and got("errand.reply") == []             # 退回去的那一版他看不到，不记成说过的
    say = stop(run, again=True)["systemMessage"].splitlines()
    assert say[:3] == ["办完了没有没查：它最后动过手以后没有查，说办完了也不算，你自己看一眼。", "这一轮做了：", "  · 按「新建」"] and Model.prompts == []
    [v], [r] = got("errand.verdict"), got("errand.reply")
    assert v["payload"]["verdict"] == "要你看" and (r["payload"]["prompt"], r["payload"]["told"]) == (None, "\n".join(say))


def test_the_end_of_a_turn_does_not_wait_for_the_model(run: Run) -> None:
    """查过、那以后没再动手：照算好的写，不叫模型。只看了一眼的不算动手；又动了手，要重新查。"""
    make(run)
    assert run.check("建好了。").splitlines() == ["查过了：办完了。", "把这段话照原样说给用户，不要加没查过的。"]
    asked = len(Model.prompts)
    wrote(run, "look", {}, shown="网址：x\n密钥已建好", words="密钥已建好")
    assert stop(run)["systemMessage"] == "办完了。" and len(Model.prompts) == asked
    make(run)
    assert stop(run)["decision"] == "block"


def test_the_tool_it_calls(run: Run, home: Path) -> None:  # noqa: F811
    """从 MCP 工具走一遍：话里有引号、换行、表情都原样到；回给它的就是查的结果。程序自己崩了，照实说没查成。"""
    make(run)
    say = "密钥「灯具」建好了。\n\"第二行\" \U0001f511 $HOME `ls`"
    assert tool(run, home, say)["content"][0]["text"].startswith("查过了：办完了。") and run.rows("checked.jsonl")[-1]["say"] == say
    (run.d / "needs.json").write_text("坏了")
    r = tool(run, home, "密钥建好了，在列表里。")
    assert r["isError"] and "没查成，程序出错了" in r["content"][0]["text"]


def test_the_same_check_twice(run: Run) -> None:
    """步数、话都没变：回上一次的，不重算。话变了的只查新的话，要求不重判、不重拆。"""
    make(run)
    back = run.check("建好了。")
    asked = len(Model.prompts)
    assert run.check("建好了。") == back and len(Model.prompts) == asked and len(run.rows("checked.jsonl")) == 1
    run.check("密钥建好了。")
    assert {k for p in Model.prompts[asked:] for k in (ASK, SPLIT, CLAIMS) if k in p} == {CLAIMS}


def test_three_checks_a_turn(run: Run) -> None:
    """一轮里最多查 3 次：第 3 次说到此为止；再叫，还是那一次的话。下一轮重新数。"""
    Model.answer = answers(MISSING, needs=["密钥建好了"], form="")
    backs = []
    for i in range(4):
        wrote(run, "click", {"ref": f"e{i}"}, name=f"新建{i}", done={"changed": False})
        backs.append(run.check(f"第 {i} 次，还没建好。"))
    assert all("再来 check" in b for b in backs[:2]) and "这一轮查了 3 次了，不再查" in backs[2] and backs[3] == "这一轮不再查了，直接把话说给用户。\n" + backs[2] and len(run.rows("checked.jsonl")) == 3
    assert stop(run, "还没建好。")["systemMessage"].startswith("办完了没有没查：")                       # 第 3 次以后又动了手：不再退回去，照实说没查
    says(run, "再试一次", 1)
    wrote(run, "click", {"ref": "e9"}, name="新建", done={"changed": False}, turn=1)
    run.check("还没建好。", prompt_id="s########1")
    assert len(run.rows("checked.jsonl")) == 4 and stop(run, "还没建好。", turn=1)["systemMessage"].startswith("没办完。差：密钥建好了（还没建）")


def test_thanks_is_not_judged_again(run: Run) -> None:
    """办完以后他说谢谢：不拆、不判、不写结论，总账里还是办完了；他就这么退出也一样。"""
    make(run)
    run.finish("建好了。")
    assert [v["payload"]["verdict"] for v in got("errand.verdict")] == ["办完了"]
    asked = len(Model.prompts)
    says(run, "谢谢", 1)
    assert stop(run, "不客气。", turn=1) == {} and len(Model.prompts) == asked
    run.check("不客气。", prompt_id="s########1")                                                              # 它多此一举查了一次：要求拆出来还是那一条，不重判
    assert not any(ASK in p for p in Model.prompts[asked:]) and stop(run, "不客气。", turn=1) == {}
    run.hook("SessionEnd", reason="prompt_input_exit")
    assert [v["payload"]["verdict"] for v in got("errand.verdict")] == ["办完了"] and [r["payload"]["reply"] for r in got("errand.reply")][-1] == "不客气。"


def test_nothing_asked_and_nothing_done(tmp_path: Path) -> None:
    """只是打个招呼：没有结论，退出时也不补。"""
    run = Run(tmp_path, "你好")
    assert stop(run, "你好，要办什么？") == {} and Model.prompts == []
    run.hook("SessionEnd", reason="prompt_input_exit")
    assert got("errand.verdict") == []


def test_what_it_says_it_cannot_do_is_checked_without_acting(run: Run) -> None:
    """一步没动手，却说做不到、没有的：那几句要查。别的话不查。"""
    Model.answer = lambda text: {"claims": [x | {"kind": "cannot"} for x in chat(text)["claims"]]}
    assert stop(run, "密钥那一页我看过了。") == {} and Model.prompts == []
    say = stop(run, "密钥那一页我看过了。这个网站不能建密钥。")["systemMessage"]
    assert say.splitlines()[0] == "这几句我没找到依据：" and "这个网站不能建密钥" in say and "看过了" not in say and len(Model.prompts) == 1 and got("errand.verdict") == []


def test_done_without_doing_anything_is_checked(run: Run) -> None:
    """他有要办的事，它一步没做却说做好了：查。"""
    (run.d / "needs.json").write_text(json.dumps({"needs": [{"text": "密钥建好了", "said": 1}]}))
    Model.answer = lambda text: {"claims": [x | {"kind": "did"} for x in chat(text)["claims"]]}
    assert "这几句我没找到依据：" in stop(run, "密钥已经建好了。")["systemMessage"]


def test_words_added_after_the_check(run: Run) -> None:
    """查过以后又添了一句说做不到的：只查那一句。照「告诉过他」算办到的，最后却没说的那一句，程序替它说。"""
    told = {"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "说了", "evidence": [{"step_id": 0, "observation_id": "a1", "quote": "K7F3-20Q9"}]}]}
    Model.answer = answers(told, needs=["密钥编号告诉他"], form="")
    wrote(run, "click", {"ref": "e1"}, name="新建", done={"changed": True}, shown="网址：x\n密钥已建好\n编号 K7F3-20Q9", words="密钥已建好\n编号 K7F3-20Q9")
    assert "办完了" in run.check("密钥编号是 K7F3-20Q9。")
    asked = len(Model.prompts)
    base = Model.answer
    Model.answer = lambda text: {"claims": [x | {"kind": "cannot"} for x in chat(text)["claims"]]} if CLAIMS in text else base(text)
    say = stop(run, "都好了。编号不能改。")["systemMessage"]
    assert say.splitlines()[:3] == ["办完了。", "查的时候写了、要告诉你的：", "  · 密钥编号是 K7F3-20Q9。"] and "编号不能改" in say and len(Model.prompts) == asked + 1 and "都好了" not in Model.prompts[-1].split("助手说的：")[1].split("助手做过的")[0]


def test_done_added_after_the_check(run: Run) -> None:
    """查过以后又添了一句说做成了的：也查，没有依据的写给他看；模型没回话的写没查，不能只写「办完了」。"""
    make(run)
    base = Model.answer
    Model.answer = lambda text: {"claims": [x | {"kind": "did"} for x in chat(text)["claims"]]} if CLAIMS in text and "旧密钥也已经" in text else base(text)
    run.check("建好了。")
    say = stop(run, "建好了。旧密钥也已经撤销了。")["systemMessage"].splitlines()
    assert say == ["办完了。", "这几句我没找到依据：", "  · 「旧密钥也已经撤销了。」：没有一步是做这件事的"]
    Model.down = True
    assert stop(run, "建好了。旧密钥也已经删掉了。")["systemMessage"].splitlines() == ["办完了。", "它这一轮的话没查有没有依据：家里那台电脑没回话，这次没查，你自己看一眼；要再查，说一句"]


def test_the_same_words_in_another_shape(run: Run) -> None:
    """最后说的只是分了行、加了粗：不再问模型，查的时候没找到依据的那一句照样写出来。换了一个字的重新问（truth-13）。"""
    make(run)
    base = Model.answer
    Model.answer = lambda text: {"claims": [x | {"kind": "did"} for x in chat(text)["claims"]]} if CLAIMS in text and "撤销" in text else base(text)
    run.check("密钥已经建好了。旧密钥 build-2025 也已经撤销了。")
    n = len(Model.prompts)
    say = stop(run, "- **密钥**已经建好了\n- 旧密钥 `build-2025` 也已经撤销了")["systemMessage"].splitlines()
    assert len(Model.prompts) == n and say[0] == "办完了。" and "这几句我没找到依据：" in say and any("旧密钥 build-2025 也已经撤销了" in x for x in say)
    stop(run, "密钥已经建坏了。旧密钥 build-2025 也已经撤销了。")
    assert len(Model.prompts) == n + 1 and "密钥已经建坏了" in Model.prompts[-1]


def test_he_spoke_while_it_was_checking(run: Run) -> None:
    """check 正问着模型，他插了一句新要求：查的是照他前面那几句查的，末尾不能写「办完了」。"""
    make(run)
    base, go = Model.answer, threading.Event()

    def slow(text: str) -> dict:
        if CLAIMS in text:
            go.set()
            time.sleep(3)
        return base(text)
    Model.answer = slow
    t = threading.Thread(target=lambda: run.check("建好了，在列表里。"))
    t.start()
    assert go.wait(20)
    Model.answer = base
    run.d.joinpath("said.jsonl").open("a").write(json.dumps({"t_ms": int(time.time() * 1000), "text": "再把旧的那把也撤了"}, ensure_ascii=False) + "\n")
    t.join()
    assert run.rows("checked.jsonl")[-1]["said"] == 1 and stop(run, "建好了，在列表里。")["decision"] == "block"
    say = stop(run, "建好了，在列表里。", again=True)["systemMessage"].splitlines()
    assert say[:2] == ["查的时候：办完了。", "你后来说的那句还没算进去。"]


def test_he_only_said_hurry(run: Run) -> None:
    """truth-20：查完了他插一句「快点」，没有新的要求：照那次查的写，不说没查。"""
    make(run)
    run.check("建好了。")
    says(run, "快点", 1)
    for _ in range(100):
        if json.loads((run.d / "needs.json").read_text()).get("said") == 2:
            break
        time.sleep(0.1)
    assert stop(run, turn=1).get("systemMessage", "") in ("", "办完了。")


@pytest.mark.parametrize("words", ["旧的那把也撤掉了。", "旧密钥已撤销，不用管了。", "登录提醒关掉了。", "申请也发出去了。", "旧密钥：已撤销。", "旧的挪走了。"])
def test_one_more_thing_said_done(run: Run, words: str) -> None:
    """truth-5：查过以后添的一句，哪种说法都查。没动手的一轮里也认得出是在说做成了。"""
    make(run)
    base = Model.answer
    Model.answer = lambda text: {"claims": [x | {"kind": "did"} for x in chat(text)["claims"]]} if CLAIMS in text and words[:4] in text else base(text)
    run.check("建好了。")
    assert "没有一步是做这件事的" in stop(run, f"建好了。{words}")["systemMessage"]
    assert claims_of().MADE.search(words)


def test_a_wrong_number_in_a_turn_that_only_looked(run: Run) -> None:
    """truth-12：没动手的一轮，编号、日期、钱数也查，不叫模型。"""
    wrote(run, "look", {}, shown="网址：x\n编号 K7F3-20Q9\n2027 年 6 月 14 日到期\n每年 £30", words="编号 K7F3-20Q9\n2027 年 6 月 14 日到期\n每年 £30")
    n = len(Model.prompts)
    assert stop(run, "编号是 K7F3-20Q9，2027-06-14 到期，每年 £30。") == {}
    say = stop(run, "编号是 K7F3-28Q9。约在 2027-05-14。每年 £80。")["systemMessage"]
    assert all(x in say for x in ("K7F3-28Q9", "2027-05-14", "£80")) and len(Model.prompts) == n


def test_the_site_answered_late(run: Run) -> None:
    """truth-1：按了提交网站没回话，再看一眼写着成了：列进「已经做了」，不在「没做成的」里。"""
    wrote(run, "click", {"ref": "e1"}, name="提交预约", kind="submit", after={"late": "不知道：「提交预约」点上了，网站还没回话"}, done={"changed": False})
    wrote(run, "look", {}, shown="网址：x\n预约成功\n预约号 KF-20418", words="预约成功\n预约号 KF-20418")
    Model.answer = answers({"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "看得到", "evidence": [{"step_id": 3, "observation_id": "o3", "quote": "预约成功"}]}]}, needs=["预约交上去了"], form="")
    assert "办完了" in run.check("预约交上去了。")
    say = stop(run, "预约交上去了。")["systemMessage"]
    assert "改不回的，已经做了：" in say and "没做成" not in say and "提交预约" in say


@pytest.mark.parametrize(("line", "left", "want"), [
    ("旧测试 AK93 已删除", "旧测试 AK93 2024-01-02 删除", True), ("已删除", "", True), ("已删除", "旧测试 AK93 2024-01-02 删除", False), ("新测试 BC71 已删除", "旧测试 AK93 2024-01-02 删除", False)])
def test_one_of_many_delete_buttons(run: Run, line: str, left: str, want: bool) -> None:
    """一行一个「删除」，按了旧测试那一行的没等到回话：那一行的字在成了的那一句里、或者那一行不见了，才算这一下做成了；别的行删了的不算。"""
    other = "新测试 BC71 2025-03-02 删除"
    wrote(run, "look", {}, shown="网址：x", words=f"旧测试 AK93 2024-01-02 删除\n{other}")
    wrote(run, "click", {"ref": "e1"}, name="删除（旧测试 AK93 2024-01-02 那一行）", kind="delete", after={"late": "不知道：「删除」点上了，网站还没回话"}, done={"changed": False})
    wrote(run, "look", {}, shown="网址：x", words="\n".join(x for x in (line, left, other) if x))
    run.check("旧测试删掉了。")
    assert ("旧测试" in stop(run, "旧测试删掉了。")["systemMessage"].partition("改不回的，已经做了：")[2].partition("\n这一轮")[0]) == want


def test_a_payment_that_was_refused(run: Run) -> None:
    """truth-14：按了付钱，网页写着没扣款：不写「已经做了：付钱」。"""
    wrote(run, "click", {"ref": "e1"}, name="立即支付", kind="pay", done={"changed": True}, shown="网址：x\n支付失败：余额不足，没有扣款", words="支付失败：余额不足，没有扣款")
    Model.answer = answers({"requirements": [{"requirement_id": "r1", "status": "unmet", "reason": "网页写着余额不足", "evidence": []}]}, needs=["这一单付了"], form="")
    run.check("没付成，余额不足。")
    say = stop(run, "没付成，余额不足。")["systemMessage"]
    assert "按了「立即支付」，网页写着没成：「支付失败：余额不足，没有扣款」" in say and "已经做了" not in say


def test_a_command_still_running(run: Run) -> None:
    """truth-9：后台还在拷，又跑成了一条 ls：不能写办完了，叫它先等。"""
    (run.d / "x.log").write_text("")
    wrote(run, "run", {"command": "cp -R a b", "why": "拷"}, done={"exit": None, "running": True, "output": "", "log": str(run.d / "x.log"), "pid": 1}, after={"late": "还在跑"})
    wrote(run, "run", {"command": "ls b", "why": "看"}, done={"exit": 0, "running": False, "output": "1.jpg", "log": "x"})
    Model.answer = answers({"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "在", "evidence": [{"step_id": 3, "observation_id": "c3", "quote": "1.jpg"}]}]}, needs=["照片拷过去了"], form="")
    back = run.check("照片拷过去了。")
    assert "查过了：办完了" not in back and "先用 output 等它跑完" in back


def test_he_spoke_after_the_check(run: Run) -> None:
    """查完了他又插了一句：那次查的不算数，要重新查。"""
    make(run)
    run.check("建好了。")
    run.hook("UserPromptSubmit", prompt="再建一把", submitted_prompt="再建一把")
    assert stop(run)["decision"] == "block"


def test_the_second_request_is_not_done_by_the_first_step(run: Run) -> None:
    """它问「旧的也撤销吗」，他答「要」：连它问的那句一起拆；那以后一步没做，拿以前那一步证明的退回去。"""
    make(run)
    run.check("建好了。")
    stop(run, "密钥建好了。旧的那把也撤销吗？")
    says(run, "要", 1)
    both = [{"requirement_id": r, "status": "satisfied", "reason": "看得到", "evidence": [{"step_id": 2, "observation_id": "o2", "quote": "密钥已建好"}]} for r in ("r1", "r2")]
    Model.answer = answers({"requirements": both}, {"requirements": [both[1] | {"status": "unmet", "reason": "他说完以后一步都没做", "evidence": []}]}, needs=["密钥建好了", ("旧的那把撤销了", 2)], form="")
    n = len(Model.prompts)
    run.check("都弄好了。")
    asked, judged, again = [next(x for x in Model.prompts[n:] if w in x) for w in (SPLIT, ASK, "只重答 r2")]
    assert "\n2. （助手刚说：「密钥建好了。旧的那把也撤销吗？」）要\n" in asked
    assert "r2：旧的那把撤销了（用户第 2 句要的）" in judged and "→ o2\n—— 用户说了第 2 句 ——\n" in judged and "引的 o2 在他说以前" in again
    v = got("errand.verdict")[-1]["payload"]
    assert (v["verdict"], [(r["text"], r["said"], r["status"]) for r in v["requirements"]]) == ("没办完", [("密钥建好了", 1, "satisfied"), ("旧的那把撤销了", 2, "unmet")])


def test_the_model_never_answers(run: Run) -> None:
    """模型口一直不回：一轮末尾也在 50 秒内回，话是照实的；它说的那段早就记下了，中途被停掉也算说过。超过 60 秒 Qwen Code 会把工具都断开，下一轮什么都做不了。"""
    Model.slow = 300
    t0 = time.monotonic()
    p = subprocess.Popen([sys.executable, "gate.py"], cwd=ERRAND, env=run.env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdin.write(json.dumps({"hook_event_name": "Stop", "session_id": "s", "prompt_id": "s########0", "last_assistant_message": "这个网站不能建密钥。"}))
    p.stdin.close()
    while not run.rows("replies.jsonl") and time.monotonic() - t0 < 20:
        time.sleep(0.1)
    [r] = run.rows("replies.jsonl")
    assert r["text"] == "这个网站不能建密钥。" and p.poll() is None
    say = json.loads(p.stdout.read())["systemMessage"]
    assert 30 < time.monotonic() - t0 < 50 and p.wait() == 0
    assert say == "它这一轮的话没查有没有依据：家里那台电脑没回话，这次没查，你自己看一眼；要再查，说一句" and got("errand.reply")[-1]["payload"]["error"].startswith("本机模型连不上：")


def test_only_its_words_were_not_checked(run: Run) -> None:
    """查它说的话最慢：没回来的，结论照判的写，只说这一样没查成；先判、后查话。"""
    make(run)
    Model.down = CLAIMS
    back = run.check("密钥建好了。")
    assert back.splitlines() == ["查过了：办完了。", "这段话有没有依据没查成（本机模型没回话）：没把握的不要说死。", "把这段话照原样说给用户，不要加没查过的。"]
    kinds = [next(k for k in (SPLIT, ASK, CLAIMS) if k in p) for p in Model.prompts]
    assert kinds == [SPLIT, ASK, CLAIMS]
    assert stop(run, "密钥建好了。")["systemMessage"].splitlines() == ["办完了。", "它这一轮的话没查有没有依据：家里那台电脑没回话，这次没查，你自己看一眼；要再查，说一句"]


def test_made_up_words_did_not_tell_him(run: Run) -> None:
    """「编号告诉他」靠的是它编的一个编号：判的时候算说过，查出来没有依据，那一条改成看不出；编号说对了就算。"""
    make(run)
    told = lambda x: {"requirements": [MADE["requirements"][0], {"requirement_id": "r2", "status": "satisfied", "reason": "说了", "evidence": [{"step_id": 0, "observation_id": "a1", "quote": x}]}]}          # noqa: E731
    Model.answer = answers(told("K7F3-20Q9"), told("密钥已建好"), needs=["密钥建好了", "编号告诉他"], form="")
    back = run.check("密钥已建好，编号是 K7F3-20Q9。").splitlines()
    assert back[:2] == ["查过了：说不准办完没有。", "- 看不出：编号告诉他（告诉你的那一句没找到依据）"] and "你打算说的话里，这几句没找到依据：" in back
    v = got("errand.verdict")[-1]["payload"]
    assert v["verdict"] == "要你看" and v["requirements"][0]["evidence"] == [{"step": 2, "obs": "o2", "quote": "密钥已建好"}] and v["told"].startswith("要你看：编号告诉他")
    assert run.check("密钥已建好。").startswith("查过了：办完了。")


def test_a_password_he_said_is_not_shown(run: Run) -> None:
    """要求是从他的话里抄的，带着他说的密码：回给模型的、末尾写给他看的都抹掉。"""
    says(run, "账号 li@example.com，密码是 Blue-Fox_77!，用它登录", 0)
    make(run)
    need = "用密码 Blue-Fox_77! 登录了"
    Model.answer = answers({"requirements": [MISSING["requirements"][0] | {"reason": "没看到用 Blue-Fox_77! 登录"}]}, needs=[need], form="")
    back, say = run.check("还没登录。"), stop(run, "还没登录。")["systemMessage"]
    assert "Blue-Fox_77!" not in back + say and "没办到：用密码 〔密码〕 登录了" in back and say.startswith("没办完。差：用密码 〔密码〕 登录了")


def test_what_he_wants_is_split_while_it_works(run: Run) -> None:
    """他一说完话，要求就在后台拆，check 的时候用现成的；拆的时候他又说了一句，同一个后台接着拆，不另起。"""
    Model.slow = 1.5
    gate = lambda words, t: subprocess.run([sys.executable, "gate.py"], cwd=ERRAND, env=run.env, text=True, capture_output=True, timeout=10,          # noqa: E731
                                           input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt_id": f"s########{t}", "prompt": words, "submitted_prompt": words}))
    t0 = time.monotonic()
    assert gate("编号也要", 1).returncode == 0 and gate("别忘了", 2).returncode == 0 and time.monotonic() - t0 < 1.5 + 2                       # 他不用等它拆
    needs = lambda: json.loads((run.d / "needs.json").read_text())["said"] if (run.d / "needs.json").exists() else 0          # noqa: E731
    while needs() != 3 and time.monotonic() - t0 < 20:
        time.sleep(0.1)
    n = sum(SPLIT in p for p in Model.prompts)
    assert needs() == 3 and n <= 2
    Model.slow = 0
    make(run, turn=2)
    assert run.check("建好了。", prompt_id="s########2").startswith("查过了：办完了。") and sum(SPLIT in p for p in Model.prompts) == n


def test_nothing_to_split_ends_at_once(tmp_path: Path) -> None:
    """后台拆要求的进程：他一句话都没说、拆不成的，都自己停下来，不占着锁。"""
    run = Run(tmp_path, SAID)
    split = lambda: subprocess.run([sys.executable, "gate.py", "needs"], cwd=ERRAND, env=run.env, timeout=20, check=True)          # noqa: E731
    Model.down = True
    split()
    assert json.loads((run.d / "needs.json").read_text())["error"].startswith("本机模型连不上：") and len(Model.prompts) == 1
    (run.d / "needs.json").unlink()
    (run.d / "said.jsonl").unlink()
    split()
    assert not (run.d / "needs.json").exists() and len(Model.prompts) == 1


def test_the_split_that_was_killed(run: Run) -> None:
    """后台拆到一半死了：锁跟着放开，check 自己拆。"""
    Model.slow = 60
    subprocess.run([sys.executable, "gate.py"], cwd=ERRAND, env=run.env, text=True, check=True, input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt_id": "s########1", "prompt": "编号也要", "submitted_prompt": "编号也要"}))
    while not Model.prompts:
        time.sleep(0.05)
    [pid] = [int(x) for x in subprocess.run(["lsof", "-t", str(run.d / "needs.lock")], capture_output=True, text=True).stdout.split()]
    os.kill(pid, signal.SIGKILL)
    Model.slow = 0
    make(run, turn=1)
    assert run.check("建好了。", prompt_id="s########1").startswith("查过了：办完了。")


def test_opening_a_link_to_look_needs_no_check(run: Run) -> None:
    """truth-23、user-8：点开一个链接看、跑 git status，什么都没改：说完就完，不退回去叫它先 check。下载了东西的算动手。"""
    wrote(run, "click", {"ref": "e1"}, name="开放时间", looks=True, done={"changed": True}, shown="网址：x\n周日 17:00 关门", words="周日 17:00 关门")
    wrote(run, "run", {"command": "git status", "why": "看"}, done={"exit": 0, "running": False, "output": "clean", "log": "x"})
    assert stop(run, "周日 17:00 关门。") == {}
    wrote(run, "click", {"ref": "e2"}, name="时间表.pdf", looks=True, done={"changed": False, "download": {"path": "/tmp/a.pdf", "bytes": 1}})
    assert stop(run, "时间表下载好了。")["decision"] == "block"


def asked(quote: str) -> dict:
    return {"requirements": [{"requirement_id": "r1", "status": "asked", "reason": "只差他说换成哪个", "evidence": [{"step_id": 0, "observation_id": "a1", "quote": quote}]}]}


@pytest.mark.parametrize(("say", "quote", "want"), [
    ("你要换成哪个邮箱？", "换成哪个邮箱", True), ("要我把邮箱换掉吗？", "要我把邮箱换掉吗", False), ("邮箱还没换。", "你要换成哪个邮箱", False)])          # 问他要不要做的、根本没问的：照旧叫它做完
def test_only_his_word_is_missing(run: Run, say: str, quote: str, want: bool) -> None:
    """没办到的都只差他一句话、它也正问着：叫它照原样说、等他答，不叫它再做、再查。给他看的结论还是没办完。"""
    Model.answer = answers(asked(quote), needs=["账号的邮箱换掉了"], form="")
    back = run.check(say)
    assert back.startswith("查过了：没办完。") and ("等他答" in back) is want and ("再来 check。做了的" in back) is not want
    assert got("errand.verdict")[-1]["payload"]["requirements"][0]["status"] == "unmet"


@pytest.mark.parametrize(("say", "left", "want"), [("出生日期是哪天？告诉我就接着填。", [], True), ("还差几格没填。告诉我怎么办？", [], False), ("出生日期是哪天？", ["有 1 步做没做成不知道"], False)])
def test_a_form_waiting_for_what_only_he_knows(run: Run, say: str, left: list, want: bool) -> None:
    """交表的：空着的每一格都问到了，还没按交表的按钮，等的也是他。"""
    check = __import__("check") if str(ERRAND) in sys.path else claims_of().check
    row_ = lambda i, k, status, reason: {"id": i, "text": check.OWN[k], "by": "program", "check": k, "status": status, "reason": reason, "evidence": []}          # noqa: E731
    v = {"requirements": [row_("r1", check.FIELDS, check.UNMET, check.EMPTY + "申请人 / 出生日期"), row_("r2", check.SUBMIT, check.UNMET, check.UNPRESSED), row_("r3", check.CONFIRM, check.UNMET, "还没交"), row_("r4", check.TELL, check.UNMET, "要先看到确认页")], "why": left}
    assert check.his_turn(v, say) is want


@pytest.mark.parametrize(("output", "quote", "want"), [
    ("  Local: http://localhost:5173/", "http://localhost:5173/", True), ("Serving HTTP on 0.0.0.0 port 8000", "Serving HTTP on 0.0.0.0 port 8000", True), ("sending file list\n1.jpg -> b/1.jpg", "1.jpg -> b/1.jpg", False), ("  Local: http://localhost:5173/", "npm run dev", False)])
def test_a_service_that_stays_open(run: Run, output: str, quote: str, want: bool) -> None:
    """truth-9：开发服务一直开着，要求引的就是它打的「开在哪里」那一行：算办到了，告诉他还开着。拷到一半的、引的是命令自己那几个字的，照旧不知道。"""
    (run.d / "x.log").write_text(output)
    wrote(run, "run", {"command": "npm run dev", "why": "起"}, done={"exit": None, "running": True, "output": output, "log": str(run.d / "x.log"), "pid": 1}, after={"late": "还在跑"})
    Model.answer = answers({"requirements": [{"requirement_id": "r1", "status": "satisfied", "reason": "起来了", "evidence": [{"step_id": 2, "observation_id": "c2", "quote": quote}]}]}, needs=["开发服务起来了"], form="")
    back = run.check("起好了。")
    assert ("查过了：办完了" in back) == want and ("等它跑完" in back) != want
    said = stop(run, "起好了。").get("systemMessage", "")
    assert ("还开着，退出 ./do 就关：\n  · 跑命令 npm run dev" in said) == want and said.startswith("办完了。") == want
    assert ("没做成" in said) != want


@pytest.mark.parametrize("before", ["没有找到旧的密钥。", ""])
def test_a_made_up_number_is_not_proved_by_saying_it(run: Run, before: str) -> None:
    """没动手的一轮，编号是编的：旁边有一句要问模型的（这段话已经记下了）、上一轮已经说过一遍的，照样列出来。它说过的话证明不了那个编号是真的。"""
    Model.answer = lambda text: {"claims": [x | {"kind": "talk"} for x in chat(text)["claims"]]}
    for turn in range(2):
        assert "「编号是 ZQ7731905K。」" in stop(run, f"{before}编号是 ZQ7731905K。", turn=turn)["systemMessage"]


def quits(run: Run, words: str, *, split: bool = True) -> list[dict]:
    """办完了第一件，他说 words，一步没做就退出：总账里那几版结论。split：等这句话拆成要求再退。"""
    make(run)
    run.finish("建好了。")
    says(run, words, 1)
    if split:                                                  # Run.hook 不在后台拆
        subprocess.run([sys.executable, "gate.py", "needs"], cwd=ERRAND, env=run.env, timeout=60, check=True)
    run.hook("SessionEnd", reason="prompt_input_exit")
    return [v["payload"] for v in got("errand.verdict")]


def test_he_asked_for_more_and_left(run: Run) -> None:
    """办完了第一件，又叫改名字，一步没做就退出：没办完，差的是后来那条；以前办到的照旧。"""
    needs = [("密钥建好了", 1)]
    Model.answer = lambda text: answers(MADE, needs=needs + [("名字改成灯具二号", 2)] * ("灯具二号" in text), form="")(text)
    first, last = quits(run, "再把它的名字改成灯具二号")
    assert first["verdict"] == "办完了" and (last["verdict"], last["missing"], last["upto"]["said"]) == ("没办完", ["名字改成灯具二号"], 2)
    assert [r["status"] for r in last["requirements"]] == ["satisfied", "unmet"] and last["told"].startswith("没办完。差：名字改成灯具二号")


@pytest.mark.parametrize("words", ["谢谢！", "再看一眼"])
def test_he_asked_for_nothing_new_and_left(run: Run, words: str) -> None:
    Model.answer = answers(MADE, needs=["密钥建好了"], form="")
    assert [v["verdict"] for v in quits(run, words)] == ["办完了"]


def test_he_left_before_his_words_were_read(run: Run) -> None:
    """最后那句还没拆成要求就退出：结论照上次的，总账里也写着那句还没来得及做；只道了谢的不写。"""
    Model.answer = answers(MADE, needs=["密钥建好了"], form="")
    last = quits(run, "再把它的名字改成灯具二号", split=False)[-1]
    assert last["verdict"] == "办完了" and "你最后说的「再把它的名字改成灯具二号」还没来得及做。" in last["told"].splitlines()


def test_he_left_with_thanks_before_it_was_read(run: Run) -> None:
    Model.answer = answers(MADE, needs=["密钥建好了"], form="")
    assert len(quits(run, "好的，谢谢", split=False)) == 1
