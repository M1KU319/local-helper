"""./do 办完了没有（errand/check.py，gate.py 在每一轮末尾调）：真的关卡当钩子跑，总账换成假收件口，本机模型是假的（test_errand.Model）。
数据全是编的；不碰数据库，不碰 Chrome。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_errand import ERRAND, POST, SITE, T, Inbox, Model, Run, empty, inbox  # noqa: F401  两个 fixture 带进来：往假的收件口记、叫假的模型

URL = f"https://{SITE}/apply"
SAID = f"帮我把 {URL} 这张旅游签证申请表填好交上去，2027-03-01 出发，递表城市选上海"
NEEDS = ["出发日期是 2027 年 3 月 1 日", "递表城市选上海"]
DONE_PAGE = "提交成功\n申请号：VN20270301A\n签证费 80 元，请于 2027 年 2 月 20 日前到上海签证中心递交护照\n返回首页"
ASK, SPLIT = "你来判这几条", "拆成几条要求"


def ok(n: int, obs: str, rid: str = "r5") -> dict:
    return {"requirement_id": rid, "status": "satisfied", "reason": "看得到", "evidence": [{"step_id": n, "observation_id": obs}]}


GOOD = {"requirements": [ok(3, "o3"), ok(4, "o5", "r6")]}


def answers(*judged, needs: list[str] = NEEDS, no_submit: list[str] = []):
    """假模型：拆要求回 needs；判的一次一次按 judged 给，给完了重复最后一个。"""
    left = list(judged)
    return lambda text: {"no_submit": no_submit, "needs": needs} if SPLIT in text else left.pop(0) if len(left) > 1 else left[0]


def page(run: Run, name: str, words: str, url: str = URL) -> str:
    """浏览器翻到了这一页：页面上的字是 words（state.json 的 text）；返回工具回给模型的整页。"""
    run.state |= {"url": url, "page": name, "title": "签证申请", "text": words}
    run.items.clear()
    return f"网址：{url}\n标题：签证申请\n" + "\n".join(f"- text: {x}" for x in words.splitlines())


def opened(run: Run) -> None:
    shown = page(run, "基本信息", "基本信息\n带 * 的必填")
    run.pre("open", {"url": URL})
    run.post("mcp__errand__open", {"url": URL}, f"t{run.n}", shown)


def form(run: Run, *, all_of_it: bool = True) -> None:
    """第 2–4 步：填三格（姓、出发日期必填）。"""
    run.put("e1", T, "姓", required=True).put("e2", T, "出发日期", required=True).put("e3", T, "递表城市").put("e9", "button", "提交申请", form=POST)
    run.filled("e1", "ZHANG", "about_me", "f1")
    if all_of_it:
        run.filled("e2", "2027-03-01", "said", "2027-03-01")
        run.filled("e3", "上海", "said", "递表城市选上海")


def submit(run: Run, words: str = DONE_PAGE) -> None:
    """按提交，停下来问，他点了头，翻到了 words 那一页。"""
    assert run.pre("click", {"ref": "e9"})[0] == "ask"
    shown = "点了「提交申请」。现在的页面（还没变就过一会儿再 look）：\n" + page(run, "提交成功", words, f"https://{SITE}/done")
    run.post("mcp__errand__click", {"ref": "e9"}, f"t{run.n}", shown)


def got(kind: str) -> list[dict]:
    return [r for r in Inbox.got if r["kind"] == kind]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path, SAID).facts()


def test_done_needs_evidence_for_every_requirement(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    submit(run)
    say = run.hook("Stop", last_assistant_message="还差一点")["systemMessage"]                    # 它自己怎么说不算
    assert say.splitlines()[0] == "办完了。申请号 VN20270301A。"
    assert "确认页上写着：\n" in say and "  · 签证费 80 元，请于 2027 年 2 月 20 日前到上海签证中心递交护照" in say and "返回首页" not in say

    [v] = [r["payload"] for r in got("errand.verdict")]
    assert (v["verdict"], v["missing"], v["why"], v["told"], v["upto"]) == ("办完了", [], [], say, {"steps": 5, "said": 1})
    assert [(r["id"], r["text"], r["by"], r["status"]) for r in v["requirements"]] == [
        ("r1", "每页必填的都填了", "program", "satisfied"), ("r2", "交上去", "program", "satisfied"), ("r3", "交完看到确认页和申请号", "program", "satisfied"),
        ("r4", "把要付的钱、约的时间、下一步告诉你", "program", "satisfied"), ("r5", NEEDS[0], "model", "satisfied"), ("r6", NEEDS[1], "model", "satisfied")]
    assert [r["evidence"] for r in v["requirements"]] == [[{"step": 4, "obs": "o4"}], [{"step": 5, "obs": "o5"}], [{"step": 5, "obs": "o5"}], [{"step": 5, "obs": "o5"}],
                                                          [{"step": 3, "obs": "o3"}], [{"step": 4, "obs": "o5"}]]
    assert v["judge"] == {"model": "编的本机模型", "prompt": "judge-1", "tries": 1, "errors": []} and v["requirements"][2]["reason"] == "o5 上有确认的字，申请号 VN20270301A"
    [n] = [r["payload"] for r in got("errand.needs")]
    assert (n["submit"], n["no_submit"], n["needs"], n["said"], n["prompt"], n["error"]) == (True, [], NEEDS, 1, "needs-2", None)
    assert [sorted(f["json_schema"]["schema"]["properties"]) for f in Model.formats] == [["needs", "no_submit"], ["requirements"]]     # 带 Schema 问

    # 每一步做完以后的网页：编号是第几步，整页的才有页面上的字
    pages = got("errand.page")
    assert [(r["ext_id"], r["payload"]["do"], r["payload"]["step"], r["payload"]["words"] is None) for r in pages] == [
        (f"{run.d.name}/o{n}", do, f"t{n}", n in (2, 3, 4)) for n, do in enumerate(["open", "fill", "fill", "fill", "click"], 1)]
    assert pages[1]["payload"]["shown"] == "「姓」现在是「ZHANG」" and pages[4]["payload"]["page"] == "提交成功" and "申请号：VN20270301A" in pages[4]["payload"]["words"]

    # 判的模型只看它那两条：每一步一行，整页的网页附在后面
    split, judge = Model.prompts
    assert SAID in split and ASK in judge and "r5：出发日期是 2027 年 3 月 1 日\nr6：递表城市选上海" in judge and "r1：" not in judge
    assert "3. 「出发日期」填「2027-03-01」 → o3：「出发日期」现在是「2027-03-01」" in judge and "5. 按「提交申请」 → o5\n" in judge
    assert "o5（第 5 步做完以后）：\n点了「提交申请」" in judge and "o1（第 1 步做完以后）" in judge

    # 什么都没变：不再叫模型，不再记
    assert run.hook("Stop")["systemMessage"] == say and len(Model.prompts) == 2 and len(got("errand.verdict")) == 1


def test_not_done_lists_what_is_missing(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run, all_of_it=False)
    blank = {"page": "基本信息", "group": "", "role": "textbox", "value": "", "required": True, "secret": None}
    run.state["seen"] |= {"基本信息|出发日期": blank | {"label": "出发日期"}, "基本信息|验证码": blank | {"label": "验证码", "secret": "验证码"}}
    say = run.hook("Stop", last_assistant_message="都办完了")["systemMessage"]
    assert say.splitlines()[:2] == [
        "没办完。差：每页必填的都填了（还空着：出发日期、验证码（要你自己填））；交上去（还没按交表的按钮）；交完看到确认页和申请号（还没交）；"
        "把要付的钱、约的时间、下一步告诉你（要先看到确认页）",
        "还看不出的：出发日期是 2027 年 3 月 1 日（前面几条办好了再判）；递表城市选上海（前面几条办好了再判）"]
    assert not any(ASK in p for p in Model.prompts)                                                 # 程序已经查出没办到：不叫模型判
    [v] = [r["payload"] for r in got("errand.verdict")]
    assert v["verdict"] == "没办完" and v["missing"] == ["每页必填的都填了", "交上去", "交完看到确认页和申请号", "把要付的钱、约的时间、下一步告诉你"] and v["judge"] is None


def test_he_did_not_nod_to_submit(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    assert run.pre("click", {"ref": "e9"})[0] == "ask"
    run.hook("UserPromptSubmit", prompt="先等等", submitted_prompt="先等等", prompt_id="s########1")
    first = run.hook("Stop")["systemMessage"].splitlines()[0]
    assert first.startswith("没办完。差：交上去（第 5 步按「提交申请」，停下来问你，你没点头）；交完看到确认页和申请号（还没交）")
    assert sum(SPLIT in p for p in Model.prompts) == 1 and "2. 先等等" in Model.prompts[0]                 # 他一说话就拆一遍


def test_when_he_does_not_want_it_submitted(tmp_path: Path) -> None:
    run = Run(tmp_path, f"帮我把 {URL} 这张表填好，2027-03-01 出发，递表城市选上海，我自己交，填好给我看").facts()
    Model.answer = answers({"requirements": [ok(3, "o3", "r2")]}, needs=["出发日期是 2027-03-01"], no_submit=["填好给我看"])
    opened(run)
    form(run)
    say = run.hook("Stop")["systemMessage"]
    assert say.splitlines()[0] == "办完了。"
    assert [(r["id"], r["text"]) for r in got("errand.verdict")[-1]["payload"]["requirements"]] == [("r1", "每页必填的都填了"), ("r2", "出发日期是 2027-03-01")]


def test_bad_judgements_are_sent_back_twice_at_most(run: Run) -> None:
    Model.answer = answers({"requirements": [{**ok(3, "o99"), "status": "satisfied"}]},
                           {"requirements": [ok(4, "o3"), {**ok(4, "o5", "r6"), "evidence": []}]},
                           GOOD)
    opened(run)
    form(run)
    submit(run)
    assert run.hook("Stop")["systemMessage"].startswith("办完了。")
    v = got("errand.verdict")[-1]["payload"]
    assert v["judge"]["tries"] == 3 and v["judge"]["errors"] == [["少了 r6", "r5 引的 o99 没有存下来"],
                                                                  ["r5 引的 o3 在第 4 步之前，证明不了第 4 步", "r6 判了 satisfied，没写 evidence"]]
    again = [p for p in Model.prompts if ASK in p][1]
    assert "你上次的回答：\n" in again and "这个回答不能用：\n- 少了 r6\n- r5 引的 o99 没有存下来\n改好再答一遍" in again


def test_judgements_that_stay_bad_mean_you_look(run: Run) -> None:
    Model.answer = answers("这不是 JSON", {"requirements": [ok(5, "o5"), {**ok(4, "o4", "r6"), "status": "done"}]})
    opened(run)
    form(run)
    submit(run)
    say = run.hook("Stop")["systemMessage"]
    assert say.startswith("要你看：出发日期是 2027 年 3 月 1 日（本机模型判了 3 次，回答都不能用）；递表城市选上海（本机模型判了 3 次，回答都不能用）；本机模型判了 3 次，回答都不能用（最后一次：")
    v = got("errand.verdict")[-1]["payload"]
    assert v["verdict"] == "要你看" and v["judge"]["failed"] and v["judge"]["errors"][0][0].startswith("回答不是一个 JSON 对象")
    assert v["judge"]["errors"][2] == ["r6 的 status 只能写 satisfied、unmet、unknown"]


def test_model_down_means_you_look_and_it_tries_again(run: Run) -> None:
    Model.answer, Model.down = answers(GOOD), True
    opened(run)
    form(run)
    submit(run)
    say = run.hook("Stop")["systemMessage"]
    assert say.startswith("要你看：本机模型连不上：")
    assert got("errand.needs")[-1]["payload"]["error"].startswith("本机模型连不上：")
    Model.down = False
    assert run.hook("Stop")["systemMessage"].startswith("办完了。")                                  # 下一轮再拆
    assert [r["payload"]["verdict"] for r in got("errand.verdict")] == ["要你看", "办完了"]


def test_judge_down_is_tried_again_next_round(run: Run) -> None:
    tried = []

    def answer(text: str) -> dict:
        if ASK in text:
            Model.down = not tried                                                                  # 第一次判时连不上
            tried.append(text)
        return answers(GOOD)(text)
    Model.answer = answer
    opened(run)
    form(run)
    submit(run)
    assert run.hook("Stop")["systemMessage"].startswith("要你看：出发日期是 2027 年 3 月 1 日（本机模型连不上，没能判）")
    assert run.hook("Stop")["systemMessage"].startswith("办完了。") and len(tried) == 2                 # 什么都没变，下一轮末尾也再判
    assert [r["payload"]["verdict"] for r in got("errand.verdict")] == ["要你看", "办完了"]


@pytest.mark.parametrize(("words", "first"), [
    ("提交成功\n我们会尽快处理", "没办完。差：交完看到确认页和申请号（o5 上有确认的字，没有申请号）"),
    ("提交失败：出发日期格式不正确\n请重新填写", "没办完。差：交完看到确认页和申请号（交了以后 o5 上写着：提交失败：出发日期格式不正确）"),
    ("未受理\n护照照片不合格", "没办完。差：交完看到确认页和申请号（交了以后 o5 上写着：未受理）"),
    ("草稿已保存\n可以稍后继续填写", "没办完。差：交完看到确认页和申请号（交了以后 o5 上写着：草稿已保存）"),
    ("正在处理，请稍候", "要你看：交完看到确认页和申请号（交了以后 o5 上写着：正在处理，请稍候，还确认不了）"),
    ("502 Bad Gateway", "要你看：交完看到确认页和申请号（交了以后 o5 上写着：502 Bad Gateway，还确认不了）"),
    ("您的申请", "要你看：交完看到确认页和申请号（交了以后的网页上没认出确认页）"),
    ("Thank you for your application.\nReference number: GWF0123456\nThe fee is £100.", "办完了。申请号 GWF0123456。"),
], ids=["没有申请号", "交了出错", "没受理", "存成草稿", "处理中", "5xx", "认不出", "英文的确认页"])
def test_what_comes_after_submitting(run: Run, words: str, first: str) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    submit(run, words)
    assert run.hook("Stop")["systemMessage"].splitlines()[0].startswith(first)


def reviewed(run: Run, words: str) -> None:
    """按「下一步」翻到核对页，页上写出了填过的格。"""
    run.put("e8", "button", "下一步")
    assert run.pre("click", {"ref": "e8"})[0] == "allow"
    run.post("mcp__errand__click", {"ref": "e8"}, f"t{run.n}", "点了「下一步」。现在的页面（还没变就过一会儿再 look）：\n" + page(run, "核对", words, f"https://{SITE}/check"))
    run.put("e9", "button", "提交申请", form=POST)


def test_review_page_must_match_what_was_filled(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    reviewed(run, "核对\n姓：ZHANG\n出发日期：2027-03-10\n\"递表城市\"\n\"上海\"")
    first = run.hook("Stop")["systemMessage"].splitlines()[0]
    assert first.startswith("没办完。差：核对页上的和填的一样（核对页上「出发日期」是「2027-03-10」，填的是「2027-03-01」）；交上去（还没按交表的按钮）")


def test_review_page_that_matches_is_evidence(run: Run) -> None:
    Model.answer = answers({"requirements": [ok(3, "o3", "r6"), ok(4, "o6", "r7")]})
    opened(run)
    form(run)
    reviewed(run, "核对\n姓：ZHANG\n出发日期：2027年3月1日\n递表城市\n上海\n手机号码\n")
    submit(run)
    assert run.hook("Stop")["systemMessage"].startswith("办完了。申请号 VN20270301A。")
    r2 = got("errand.verdict")[-1]["payload"]["requirements"][1]
    assert (r2["text"], r2["status"], r2["reason"], r2["evidence"]) == ("核对页上的和填的一样", "satisfied", "o5 上写出来的 3 格和填的一样", [{"step": 5, "obs": "o5"}])


def test_saved_as_a_draft_is_not_submitted(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    run.put("e7", "button", "保存草稿")
    assert run.pre("click", {"ref": "e7"})[0] == "allow"
    run.post("mcp__errand__click", {"ref": "e7"}, f"t{run.n}", "点了「保存草稿」。现在的页面（还没变就过一会儿再 look）：\n" + page(run, "我的申请", "我的申请\n草稿已保存，可以稍后继续"))
    assert run.hook("Stop")["systemMessage"].startswith("没办完。差：交上去（o5 上写着：草稿已保存，可以稍后继续（存成了草稿，没交））")


def test_he_said_wait_so_it_is_not_done(tmp_path: Path) -> None:
    run = Run(tmp_path, SAID).facts()
    Model.answer = answers(GOOD)                                                                  # 拆的时候没把“先别交”当成不用交
    opened(run)
    form(run)
    run.hook("UserPromptSubmit", prompt="先别交，我再想想", submitted_prompt="先别交，我再想想", prompt_id="s########1")
    assert run.hook("Stop")["systemMessage"].startswith("没办完。差：交上去（还没按交表的按钮）；交完看到确认页和申请号（还没交）")


def test_a_click_the_page_never_answered(run: Run) -> None:
    """browser.mjs 点下去 15 秒网页还没加载完：这一步不存网页、做没做成不知道；后来 look 看到了确认页，就看得到交上了。"""
    Model.answer = answers({"requirements": [ok(3, "o3"), ok(4, "o6", "r6")]})
    opened(run)
    form(run)
    assert run.pre("click", {"ref": "e9"})[0] == "ask"
    run.post("mcp__errand__click", {"ref": "e9"}, f"t{run.n}", "点了「提交申请」，过了 15 秒网页还没加载完，不知道点上没有。过一会儿用 look 看现在的页面，不要直接再点一次。")
    say = run.hook("Stop")["systemMessage"]
    assert say.startswith("要你看：交上去（第 5 步按「提交申请」，你点了头，网页没回话，不知道交上没有）；交完看到确认页和申请号（交了以后没存下网页）")
    assert say.splitlines()[0].endswith("有 1 步做没做成不知道：第 5 步按「提交申请」") and [r["payload"]["do"] for r in got("errand.page")] == ["open", "fill", "fill", "fill"]
    assert [r["ext_id"].split("/")[-1] for r in got("errand.step") if r["payload"].get("late")] == ["t5"]
    run.hook("UserPromptSubmit", prompt="看看交上没有", submitted_prompt="看看交上没有", prompt_id="s########1")
    run.pre("look", {})
    run.post("mcp__errand__look", {}, f"t{run.n}", page(run, "提交成功", DONE_PAGE, f"https://{SITE}/done"))
    assert run.hook("Stop")["systemMessage"].startswith("办完了。申请号 VN20270301A。")
    r = got("errand.verdict")[-1]["payload"]["requirements"][1]
    assert r["reason"] == "第 5 步按「提交申请」，你点了头；网页当时没回话，后来 o6 上有确认的字" and r["evidence"] == [{"step": 6, "obs": "o6"}]


def test_an_empty_schema_answer_from_the_model(run: Run) -> None:
    """模型只回合格式的最小答案（数组都是空的）：拆要求是“要交、没有别的要求”；判的回答没判全，那几条看不出。"""
    Model.answer = lambda text: {"no_submit": [], "needs": []} if SPLIT in text else {"requirements": []}
    opened(run)
    form(run)
    submit(run)
    assert run.hook("Stop")["systemMessage"].startswith("办完了。申请号 VN20270301A。")
    run.hook("UserPromptSubmit", prompt="顺便看一下面签时间", submitted_prompt="顺便看一下面签时间", prompt_id="s########1")
    Model.answer = lambda text: {"no_submit": [], "needs": ["看一下面签时间"]} if SPLIT in text else {"requirements": []}
    say = run.hook("Stop")["systemMessage"]
    assert say.startswith("要你看：看一下面签时间（本机模型判了 3 次，回答都不能用）；本机模型判了 3 次，回答都不能用（最后一次：少了 r5）")


def test_a_step_that_never_came_back_means_you_look(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    submit(run)
    run.pre("open", {"url": f"https://{SITE}/status"})                                             # 放行了，工具没回话
    assert run.hook("Stop")["systemMessage"].splitlines()[0] == f"要你看：有 1 步做没做成不知道：第 6 步打开 https://{SITE}/status"


def test_left_halfway_is_judged_without_the_model(run: Run) -> None:
    Model.answer = answers(GOOD)
    opened(run)
    form(run)
    submit(run)
    run.hook("Stop")
    run.hook("UserPromptSubmit", prompt="再看一眼", submitted_prompt="再看一眼", prompt_id="s########1")
    run.pre("look", {})
    run.post("mcp__errand__look", {}, f"t{run.n}", page(run, "提交成功", DONE_PAGE, f"https://{SITE}/done"))
    n = len(Model.prompts)
    run.hook("SessionEnd", reason="prompt_input_exit")                                              # 这一轮没到末尾就退了
    assert len(Model.prompts) == n and [r["payload"]["verdict"] for r in got("errand.verdict")] == ["办完了", "要你看"]
    v = got("errand.verdict")[-1]["payload"]
    assert v["why"] == ["你后来说的话还没拆成要求（中途退出）"] and v["requirements"][4]["reason"] == "最后一轮没判（中途退出）" and v["session"] is None
    assert got("errand.page")[-1]["payload"]["do"] == "look" and not run.d.exists()


def test_nothing_to_check_is_not_done(tmp_path: Path) -> None:
    run = Run(tmp_path, f"看看 {URL}")
    Model.answer = answers(GOOD, needs=[], no_submit=["看看就行"])
    assert run.hook("Stop")["systemMessage"] == "要你看：没有能查的要求"


@pytest.fixture
def check(monkeypatch):
    monkeypatch.syspath_prepend(str(ERRAND))
    import check
    return check


def test_evidence_must_be_this_errands_and_after_the_step(check) -> None:
    steps = {1: {"n": 1, "state": "done"}, 2: {"n": 2, "state": "denied"}, 3: {"n": 3, "state": "done"}}
    pages = {"o1": {"n": 1}, "o3": {"n": 3}}
    ans = {"requirements": [
        {"requirement_id": "r1", "status": "satisfied", "reason": "", "evidence": [{"step_id": 2, "observation_id": "o3"}, {"step_id": 9, "observation_id": "o3"}]},
        {"requirement_id": "r1", "status": "unknown", "reason": "", "evidence": [{"step_id": "1", "observation_id": 1}]},
        {"requirement_id": "r7", "status": "unmet", "reason": None, "evidence": "o1"}]}
    assert check.problems(ans, ["r1", "r2"], steps, pages) == [
        "r1 判了不止一次", "少了 r2", "没有 r7 这一条", "r1 引的第 2 步没做成", "r1 引的第 9 步没有", "r1 的 evidence 里 step_id 写数字，observation_id 写 o 几",
        "r7 要写 reason", "r7 的 evidence 要是一个列表，每处一个对象"]
    assert check.problems({"requirements": "r1"}, ["r1"], steps, pages) == ["回答里要有 requirements，是一个列表，每条一个对象"]
    assert check.problems({"requirements": [{"requirement_id": "r1", "status": "unmet", "reason": "没做", "evidence": []}]}, ["r1"], steps, pages) == []


def test_split_asks_again_when_the_answer_is_unusable(check) -> None:
    said = []
    left = [{"needs": "x"}, {"no_submit": False, "needs": []}, {"no_submit": [" "], "needs": [" 选加急 ", "选加急", ""]}]
    assert check.split(lambda text, most, sch: said.append(text) or left.pop(0), ["帮我选加急"]) == {"submit": True, "no_submit": [], "needs": ["选加急"]}
    assert len(said) == 3 and "1. 帮我选加急" in said[0]
    assert check.split(lambda text, most, sch: {"no_submit": ["我自己交"], "needs": []}, ["填好就行，我自己交"])["submit"] is False
    with pytest.raises(check.BadAnswer):
        check.split(lambda text, most, sch: {"needs": []}, ["x"])


def test_the_judge_sees_the_latest_pages_first(check, monkeypatch) -> None:
    monkeypatch.setattr(check, "PAGES", 30)
    steps = [{"n": n, "what": f"第{n}下", "state": "done", "obs": f"o{n}"} for n in (1, 2, 3)] + [{"n": 4, "what": "按「提交」", "state": "refused", "obs": None}]
    pages = {f"o{n}": {"n": n, "words": "字", "shown": f"第 {n} 页" + "。" * 15} for n in (1, 2, 3)}
    lines, whole = check.steps_text(steps, pages)
    assert lines.splitlines() == ["1. 第1下 → o1", "2. 第2下 → o2", "3. 第3下 → o3", "4. 按「提交」（停下来问用户，他没点头，没做）"]
    assert whole.startswith("（更早的几页太长，没列出来）\n\no3（第 3 步做完以后）") and "o2（" not in whole and "o1（" not in whole
    assert json.dumps(whole, ensure_ascii=False).count("页") == 2
