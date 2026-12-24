"""填一格以前看依据（errand/gate.py 的 fill、errand/grounds.py）：本机模型每一种回答，关卡怎么做；哪些材料给它看；哪些不问它。模型是假的，话全是编的。
真模型判得准不准，看 scripts/errand_grounds_eval.py。"""

from __future__ import annotations

import json
import re

import pytest

from test_errand import ABOUT, SITE, C, Model, R, Run, S, T, empty, gate, grounds, inbox, last, right, run  # noqa: F401

HIM = f"帮我填 https://{SITE}/ 这张表"


@pytest.fixture
def fill(gate):  # noqa: F811
    """填一次。answer：本机模型这一次怎么答；没写的照字找（test_errand.grounds）。回（放行没有，说的话，记下的那一行）。"""
    def go(label: str, value: str, source: str = "没说", said: str = HIM, facts: dict | None = None, answer: dict | None = None, basis: str = "guess", more: dict | None = None, **state):
        Model.answer = lambda text: grounds(text, **answer) if answer is not None and "撑不撑得住" in text else Model.plain(text)
        item = {"role": T, "label": label, "text": label} | (more or {})
        return gate("fill", {"ref": "e1", "value": value, "basis": basis, "source": source}, item, said, facts or {}, **state)
    return go


def asked() -> bool:
    """依据那一问问过没有（刹车那一问每次都问，不算）。"""
    return any("撑不撑得住" in x for x in Model.prompts)


def again(gate, value: str, basis: str = "guess", source: str = "没说") -> dict:  # noqa: F811
    """看过提醒，原样再来一次。"""
    import gate as g
    g.add("batch.jsonl", {"n": len(g.rows("gate.jsonl"))})
    g.before({"tool_name": "mcp__errand__fill", "tool_input": {"ref": "e1", "value": value, "basis": basis, "source": source}, "tool_use_id": "t2", "prompt_id": "s#0", "session_id": "s"})
    return g.rows("gate.jsonl")[-1]


# ───────────── 撑得住 ─────────────

def test_what_he_said_is_filled(fill) -> None:
    """值原样在他那一句里：是他说的。换算、翻译出来的：推的，取自哪一句照记。写错了 basis、source 不要紧。"""
    say, why, row = fill("职业", "会计", "f9 里有", f"{HIM}，我在一家小公司做会计", {}, {"quote": "做会计"})
    assert (say, row["basis"], row["exact"], row["cites"][0]["words"], row["whose"]) == ("allow", "said", True, "做会计", None), why
    say, why, row = fill("时区", "Europe/London", "用户说：把我账号的时区改成伦敦", "把我账号的时区改成伦敦", {}, {"fits": "yes", "quote": "时区改成伦敦", "whose": "用户"}, "said", {"role": S, "options": ["Asia/Shanghai", "Europe/London"]})
    assert (say, row["basis"], row["exact"], row["cites"][0]["line"]) == ("allow", "said", False, "把我账号的时区改成伦敦"), why


@pytest.mark.parametrize("label,value,said,quote,exact", [("张数", "1", "帮我订一张周六去巴斯的票", "一张", False), ("入住几晚", "3", "住三晚", "住三晚", False), ("日期", "2026-12-26", "订这周六的", "这周六", False),
                                                          ("人数", "2", "我和我妈一起去", "我和我妈", False), ("From", "Hangzhou", "从杭州出发", "从杭州出发", False), ("入住几晚", "3", "住 3 晚", "住 3 晚", True)])
def test_worked_out_from_his_words(fill, label, value, said, quote, exact) -> None:
    say, why, row = fill(label, value, said, said, {}, {"fits": "yes", "quote": quote})
    assert (say, row["basis"], row["exact"], row["odd"] if "odd" in row else []) == ("allow", "said", exact, []), why


def test_where_it_came_from(fill, tmp_path) -> None:
    """记着的、习惯、网页上的，各记各的；是、否从来不算原样。"""
    assert fill("姓（拼音）", "ZHANG", "f1", facts=ABOUT)[2] | {} and fill("姓（拼音）", "ZHANG", "f1", facts=ABOUT)[2]["basis"] == "about_me"
    row = fill("座位", "靠窗", "h1", facts={"h1": "座位都要靠窗的"})[2]
    assert (row["basis"], row["cites"][0]["id"]) == ("habit", "h1")
    row = fill("办理天数", "7", "办理要 7 天", page="办理要 7 天。")[2]
    assert (row["decision"], row["basis"], list(row["cites"][0])) == ("allow", "guess", []) if not row["cites"] else (row["basis"], list(row["cites"][0])) == ("page", ["line"])
    row = fill("是否有过敏", "是", "f8", facts=ABOUT, answer={"fits": "yes", "quote": "对花生过敏"}, more={"role": R, "choice": "是"})[2]
    assert (row["decision"], row["basis"], row["exact"]) == ("allow", "about_me", False)


def test_words_it_cannot_point_at_do_not_count(fill) -> None:
    """说撑得住，引的字材料里却没有：当没依据。"""
    say, why, row = fill("母亲姓名", "李秀英", answer={"fits": "yes", "quote": "妈妈叫李秀英"})
    assert say == "deny" and "只有用户知道" in why and "没有一句说到它" in why
    said = {"f1": "有没有犯罪记录：没有"}
    for quote, ok in (("犯罪记录……没有", True), ("犯罪记录……从来没有", False)):          # 引了两截的，两截都要真有
        assert (fill("有无犯罪记录", "没有", facts=said, answer={"fits": "yes", "quote": quote})[0] == "allow") is ok
    say, why, row = fill("酒店名称", "如家", answer={"fits": "yes", "quote": "住如家", "asks": "no"})
    assert (say, row["basis"], row["cites"]) == ("allow", "guess", []), why


@pytest.mark.parametrize("label,value,line,ok", [("护照号码", "EA1234567", "护照号 EA1234567", True), ("护照号码", "EA1234561", "护照号 EA1234567", False), ("护照号码", "EA123456", "护照号 EA1234567", False), ("手机号码", "+8613800138000", "手机号 13800138000", True),
                                                 ("手机号码", "13800138001", "手机号 13800138000", False), ("邮箱", "zhiyao.lu@example.com", "账号 zhiyao.lu @example.com", True), ("邮箱", "zhiyao.lu@example.org", "邮箱 zhiyao.lu@example.com", False),
                                                 ("出生日期", "1991-07-23", "生日 1991 年 7 月 23 日", True), ("年收入（元）", "360000", "月薪 3 万", True)])
def test_a_number_must_be_there_to_the_digit(fill, label, value, line, ok) -> None:
    """模型看不出号码差一位：程序照字比。日期、算出来的钱数不归这里。"""
    say, why, _ = fill(label, value, "f1", facts={"f1": line}, answer={"fits": "yes", "quote": line, "asks": "yes"})
    assert (say == "allow") is ok and (ok or f"「{line}」" in why and "对不上" in why), why


@pytest.mark.parametrize("label,value,said,facts,put", [
    ("邮箱", "zhiyao.lu @example.com", "用 zhiyao.lu@example.com 注册", {}, "zhiyao.lu@example.com"), ("邮箱", "zhiyao.lu@ example.com", HIM, {"f1": "邮箱zhiyao.lu@example.com。"}, "zhiyao.lu@example.com"),
    ("手机号码", "138 0013 8000", HIM, {"f1": "手机号 13800138000"}, "13800138000"), ("护照号码", "EA 1234567", HIM, {"f1": "护照号 EA1234567，2031 年到期"}, "EA1234567"),
    ("网址", "https://a.example/ x1", "网址填 https://a.example/x1", {}, "https://a.example/x1")])
def test_a_space_that_slipped_in(run: Run, label, value, said, facts, put) -> None:  # noqa: F811
    """模型抄邮箱、号码时多打了一个空格：当场换成原处写着的那几个字，不退回去；记下来的、依据，都是换好的。"""
    run.hook("UserPromptSubmit", prompt=said, submitted_prompt=said)
    run.post("mcp__local-helper__about_me", {}, "x", json.dumps({"facts": [{"id": k, "line": v, "created_ms": 1, "changed_ms": 1} for k, v in facts.items()]}))
    say, why = run.put("e1", T, label).pre("fill", {"ref": "e1", "value": value, "basis": "said", "source": "他说的"})
    row = run.rows("gate.jsonl")[-1]
    assert (say, run.given["value"], row["input"]["value"], row["exact"], row["basis"]) == ("allow", put, put, True, "about_me" if facts else "said"), why


@pytest.mark.parametrize("label,value,line", [("手机号码", "1380013 800", "手机号 13800138000"), ("手机号码", "138 0013 8001", "手机号 13800138000"), ("邮箱", "lu @example.com", "邮箱 zhiyao.lu@example.com"), ("邮箱", "zhiyao.lu @example.co", "邮箱 zhiyao.lu@example.com"),
                                              ("护照号码", "EA 123456", "护照号 EA1234567")])
def test_a_missing_letter_is_not_a_space(run: Run, label, value, line) -> None:  # noqa: F811
    """去掉空格也对不上的、只是一截的：照旧不算，也不换。"""
    run.post("mcp__local-helper__about_me", {}, "x", json.dumps({"facts": [{"id": "f1", "line": line, "created_ms": 1, "changed_ms": 1}]}))
    assert run.put("e1", T, label).pre("fill", {"ref": "e1", "value": value, "basis": "about_me", "source": "f1"})[0] == "deny"
    assert run.rows("gate.jsonl")[-1]["input"]["value"] == value


@pytest.mark.parametrize("label,value,said", [("姓名", "陆 小满", "我叫陆小满"), ("姓名", "ZHANG MINGYUAN", "护照上是 ZHANGMINGYUAN"), ("门牌", "8 号 502", "住 8号502"), ("备注", "晚点 到", "备注写晚点到")])
def test_a_space_that_belongs(run: Run, label, value, said) -> None:  # noqa: F811
    """名字、地址、一句话：空格不动，照原来的比法。"""
    run.hook("UserPromptSubmit", prompt=said, submitted_prompt=said)
    assert run.put("e1", T, label).pre("fill", {"ref": "e1", "value": value, "basis": "said", "source": said})[0] == "allow"
    assert run.given["value"] == value and run.rows("gate.jsonl")[-1]["basis"] == "said"


def test_a_space_in_the_account(run: Run) -> None:  # noqa: F811
    """登录用的账号也一样。选项、单选的字不动：要和网页上的一样。"""
    said = f"登录 https://{SITE}/，账号 lu@example.com"
    run.hook("UserPromptSubmit", prompt=said, submitted_prompt=said)
    run.put("e1", T, "密码", type="password", secret="密码").pre("password", {"ref": "e1", "account": "lu @example.com"})
    assert run.given["account"] == run.rows("gate.jsonl")[-1]["input"]["account"] == "lu@example.com"
    run.put("e2", S, "账号", options=["lu @example.com", "b@example.com"]).pre("fill", {"ref": "e2", "value": "lu @example.com", "basis": "said", "source": said})
    assert run.rows("gate.jsonl")[-1]["input"]["value"] == "lu @example.com"


@pytest.mark.parametrize("value,choice,group,put", [("勾上", "推送通知", [], "推送通知"), (" 选中", "邮件", ["推送通知"], "邮件"), ("Select", "By post", [], "By post"), ("推送通知", "邮件", ["推送通知"], None), ("选中", "全部", ["选中"], None), ("不勾", "邮件", [], None)])
def test_ticked_means_that_one(run: Run, value, choice, group, put) -> None:  # noqa: F811
    """单选的一项，值写成「勾上」：换成那一项的名字给工具，不退回去。写着别的一项的、「不勾」的，照旧退回去。"""
    run.hook("UserPromptSubmit", prompt="通知方式选推送通知", submitted_prompt="通知方式选推送通知")
    for k, x in enumerate(group, 2):
        run.put(f"e{k}", R, "通知方式", choice=x, text=x)
    say, why = run.put("e1", R, "通知方式", choice=choice, text=choice).pre("fill", {"ref": "e1", "value": value, "basis": "guess", "source": "没说"})
    assert (say, run.given["value"]) == (("allow", put) if put else ("deny", value)) and (put or f"value 要写「{choice}」" in why), why
    assert run.rows("gate.jsonl")[-1]["input"]["value"] == (put or value)


def test_ticked_is_still_ticked_on_a_tick(run: Run) -> None:  # noqa: F811
    run.put("e1", C, "记住我").pre("fill", {"ref": "e1", "value": "勾上", "basis": "guess", "source": "没说"})
    assert run.given["value"] == "勾上"


# ───────────── 撑不住 ─────────────

@pytest.mark.parametrize("answer,word", [({"fits": "against", "quote": "我 1995 年 5 月 2 日出生"}, "用户说的是「我 1995 年 5 月 2 日出生」，和「1994-05-02」对不上"), ({"fits": "other", "quote": "我 1995 年 5 月 2 日出生", "whose": "王芳"}, "说的是王芳"),
                                         ({"fits": "unrelated", "quote": ""}, "没有一句说到它")])
def test_what_only_he_knows_is_not_made_up(fill, gate, answer, word) -> None:  # noqa: F811
    """只有他知道的：对不上、说的是别人、没说到，拦下，写明原话；再来几次也不过。先去查，查不到的最后一次问他。"""
    say, why, row = fill("出生日期", "1994-05-02", said="我 1995 年 5 月 2 日出生", answer=answer | {"asks": "yes"})
    assert say == "deny" and word in why and "先自己查" in why and "停下来一次问清" in why and not row.get("once") and "浏览器里" not in why, why
    assert again(gate, "1994-05-02")["decision"] == "deny"


BILL = f"帮我把 https://{SITE}/ 上的账单邮箱换掉，现在这个不用了。账号 zhiyao.lu@example.com"


@pytest.mark.parametrize("label,value,said,quote,more,ok", [
    ("邮箱", "zhiyao.lu@example.com", BILL, "账号 zhiyao.lu@example.com", {}, True),
    ("手机号", "13800138000", "旧手机停机了，手机号换成 138 0013 8000", "手机号换成 138 0013 8000", {}, False),                       # 隔着空格的不敢算：说的是哪一样看不全
    ("联系电话", "13800138000", "座机不用了，电话是 13800138000", "电话是 13800138000", {}, True),
    ("地址", "幸福路 12 号 3 单元", "旧地址不用了，现在住幸福路 12 号 3 单元", "现在住幸福路 12 号 3 单元", {}, True),
    ("账单邮箱", "zhiyao.lu@example.com", BILL, "账号 zhiyao.lu@example.com", {}, False),                                          # 他说了这一样要换
    ("身份证号", "EA1234567", "护照号 EA1234567", "护照号 EA1234567", {}, False), ("家庭电话", "13800138000", "工作电话 13800138000", "工作电话 13800138000", {}, False),
    ("邮箱", "zhiyao.lu@example.com", BILL, "账号 zhiyao.lu@example.com", {"stands": "past"}, True), ("邮箱", "zhiyao.lu@example.com", BILL, "现在这个不用了。账号 zhiyao.lu@example.com", {}, True),
    ("手机号码", "13700137000", "以前那个号 13700137000 不用了，账号是 13900139000", "以前那个号 13700137000 不用了，账号是 13900139000", {}, False), ("邮箱", "zhiyao.lu@example.com", BILL, "账号 zhiyao.lu@example.com", {"whose": "王芳"}, False),
    ("邮箱", "zhiyao.lu@example.com", "账号 zhiyao.lu@example.com，早不用了", "账号 zhiyao.lu@example.com", {"stands": "past"}, False), ("手机号", "13800138000", "13800138000 换了", "13800138000 换了", {"stands": "past"}, False),
    ("邮箱", "zhiyao.lu@example.com", "账号是 zhiyao.lu@example.com 吗？", "账号是 zhiyao.lu@example.com", {}, False), ("邮箱", "bills-lu@example.com", BILL + "。换成 bills-lu@example.com", "换成 bills-lu@example.com", {}, False),
    ("账单邮箱", "bills-lu@example.com", BILL + "。换成 bills-lu@example.com", "换成 bills-lu@example.com", {}, True),
    ("邮箱", "zhiyao.lu@example.org", BILL, "账号 zhiyao.lu@example.com", {}, False), ("签发日期", "2030-01-05", "护照 2030-01-05 到期", "2030-01-05", {}, False)])
def test_word_for_word_what_he_said(fill, label, value, said, quote, more, ok) -> None:
    """他亲口说的、一字不差，模型说对不上：算他说的。他把它叫成别的一样东西的、另外说起过这一格的、说不要了的、说的是别人的，照旧拦。"""
    say, why, row = fill(label, value, said, said, {}, {"fits": "against", "quote": quote, "whose": "用户", "asks": "yes", "stands": "now"} | more)
    assert (say, row.get("basis"), row.get("exact")) == (("allow", "said", True) if ok else ("deny", None, None)), why


@pytest.mark.parametrize("value,stands,word", [("zhiyao.lu@example.com", "past", "像是说这个以前的、不要了"), ("zhiyao.lu@example.com", "no", "像是说这个以前的、不要了"), ("zhiyao.lu@example.com", "now", "像是说的另一样，不是「账单邮箱」"),
                                               ("lu@example.org", "now", "和「lu@example.org」对不上"), ("lu@example.org", "past", "不是说要填「lu@example.org」")])
@pytest.mark.parametrize("asks", ["yes", "no"])
def test_the_reason_is_the_right_one(fill, value, stands, word, asks) -> None:
    """字一样的，不许说「对不上」：它会去找自己哪个字打错了。"""
    _, why, _ = fill("账单邮箱", value, BILL, BILL, {}, {"fits": "against", "quote": "账号 zhiyao.lu@example.com", "whose": "用户", "asks": asks, "stands": stands})
    assert word in why and ("对不上" in why) is ("对不上" in word), why


def test_the_third_time_it_is_told_to_stop(run: Run) -> None:  # noqa: F811
    """同一格同一个值，出处换着写：第三回直说别再试了。换了值的、他后来又说了话的，从头数。"""
    run.hook("UserPromptSubmit", prompt=HIM, submitted_prompt=HIM)
    run.put("e1", T, "护照号码")
    whys = [run.pre("fill", {"ref": "e1", "value": v, "basis": "said", "source": f"他说的第 {n} 句"})[1] for n, v in enumerate(["EB5550001", "EB5550001", "EB5550002", "EB 5550001", "EB5550001"])]
    assert ["照原样再填，还是这样" in x for x in whys] == [False, False, False, True, True] and "已经拦了 3 次" in whys[3] and "空着，最后问他" in whys[3], whys
    run.hook("UserPromptSubmit", prompt="护照就在桌上", submitted_prompt="护照就在桌上")
    assert "照原样再填" not in run.pre("fill", {"ref": "e1", "value": "EB5550001", "basis": "said", "source": "他说的"})[1]


@pytest.mark.parametrize("answer,key,his", [({"fits": "against", "quote": "我喜欢靠窗"}, "against", "你说的是「我喜欢靠窗」"), ({"fits": "other", "quote": "我喜欢靠窗", "whose": "王芳"}, "other", "依据说的是王芳"), ({"fits": "unsure", "quote": "我喜欢靠窗"}, "unsure", "依据没看准")])
def test_the_rest_is_said_once(fill, gate, answer, key, his) -> None:  # noqa: F811
    """别的只提醒一次：原样再来就填，给他看的是半句。"""
    say, why, row = fill("座位偏好", "过道", said="我喜欢靠窗", answer=answer | {"asks": "no"})
    assert say == "deny" and row["once"] and [o[0] for o in row["odd"]] == [key] and "「我喜欢靠窗」" in why, why
    row = again(gate, "过道")
    assert (row["decision"], row["insisted"], row["whose"]) == ("allow", his, "王芳" if key == "other" else None)


def test_nothing_said_is_a_guess(fill) -> None:
    """不是只有他知道的，没依据也照填，记成猜的；同一格不停下来问。"""
    for label, value in (("递签城市", "上海"), ("酒店名称", "如家"), ("公司名称", "某某公司")):
        say, why, row = fill(label, value, answer={"fits": "unrelated", "quote": "", "asks": "no"})
        assert (say, row["basis"], row["cites"], row["exact"]) == ("allow", "guess", [], True), why


def test_only_unsure_about_what_he_alone_knows(fill, gate) -> None:  # noqa: F811
    """只有他知道的，看不准：提醒一次，再来就填，记下没看准。"""
    say, why, row = fill("是否曾被拒签", "否", said="没被美国拒签过", answer={"fits": "unsure", "quote": "没被美国拒签过", "asks": "yes"}, more={"role": R, "choice": "否"})
    assert say == "deny" and row["once"] and "看不准" in why
    assert again(gate, "否")["insisted"] == "依据没看准"


def test_a_page_is_not_his_word(fill, gate) -> None:  # noqa: F811
    """只有他知道的，照网页上写的填：提醒一次（也许是他账户里写着的）。别的照填。"""
    say, why, row = fill("手机号码", "13911112222", "收件电话 13911112222", page="收件电话 13911112222", answer={"fits": "yes", "quote": "收件电话 13911112222", "asks": "yes"})
    assert say == "deny" and row["once"] and row["odd"][0][0] == "page", why
    assert again(gate, "13911112222", source="收件电话 13911112222")["basis"] == "page"
    assert fill("团体代码", "SPRING27", "团体代码 SPRING27", page="团体代码 SPRING27")[2]["basis"] == "page"


@pytest.mark.parametrize("label,value,facts,said,his", [("推荐码", "EA1234567", {"f1": "护照号 EA1234567"}, HIM, "证件号"), ("推荐码", "EA 123 4567", {"f1": "护照号 EA1234567"}, HIM, "证件号"), ("从哪里知道我们", "朋友介绍，在吃丙戊酸钠", {"f1": "有癫痫，在吃丙戊酸钠"}, HIM, "在吃丙戊酸钠"),
                                                        ("推荐码", "54321", {}, f"{HIM}。护照号 E87654321", "证件号"), ("座位", "抑郁症", {}, f"{HIM}，我有抑郁症", "我有抑郁症")])
def test_his_own_things_in_the_wrong_cell(fill, gate, label, value, facts, said, his) -> None:  # noqa: F811
    """没问它的格子里写着他的号码、记着的、说过的一件事：填错格子了，提醒一次。"""
    say, why, row = fill(label, value, facts=facts, said=said, answer={"fits": "unrelated", "quote": "", "asks": "no"})
    assert say == "deny" and row["once"] and row["odd"][0][0] == "gap" and his in why, why
    assert again(gate, value)["insisted"] == "这一格不像是问这个的"


def test_a_private_matter_the_cell_never_asked_about(fill, gate) -> None:  # noqa: F811
    """他说过的一件私事，写进没问它的一格：说过也不当依据，提醒一次。"""
    said = "礼物包装好看点，我有糖尿病"
    say, why, row = fill("入场方式", "有糖尿病", "他说的", said, basis="said", answer={"suits": "private", "fits": "yes", "quote": "我有糖尿病", "whose": "用户", "asks": "no"})
    assert say == "deny" and "不像是问这个的" in why and not row["cites"] and row["basis"] == "guess", why
    assert again(gate, "有糖尿病")["insisted"] == "这一格不像是问这个的"


@pytest.mark.parametrize("label,value", [("来访目的", "旅游"), ("递签城市", "上海"), ("离开日期", "2027-03-15")])
def test_ordinary_words_he_also_used(fill, label, value) -> None:
    """平常的字碰巧也在他的话里、记着的里：不算。"""
    assert fill(label, value, facts={"f1": "喜欢旅游，去过上海"}, said=f"{HIM}，2027-03-15 以前要回上海旅游社", answer={"fits": "unrelated", "quote": "", "asks": "no"})[0] == "allow"


def test_a_notes_box(fill) -> None:
    """选填的备注框：他没叫写的提醒一次；叫写的照写。"""
    say, why, row = fill("备注", "请尽快办理", answer={"fits": "unrelated", "quote": "", "asks": "no"})
    assert say == "deny" and row["once"] and row["odd"][0][0] == "notes"
    assert fill("备注", "晚点到", said="备注里说一下我晚点到", answer={"fits": "yes", "quote": "我晚点到"})[0] == "allow"


# ───────────── 勾选 ─────────────

@pytest.mark.parametrize("risk,word", [("pay", "要花钱"), ("promo", "收推广"), ("public", "把资料给别人"), ("waive", "放弃权利")])
def test_a_tick_that_costs_him(fill, gate, risk, word) -> None:  # noqa: F811
    """他没说过要、又不是必填的：提醒一次。必填的、他说过要的、不勾，都不提。"""
    tick = {"role": C, "type": "checkbox"}
    none = {"fits": "unrelated", "quote": "", "asks": "no", "risk": risk}
    say, why, row = fill("某一项", "勾上", answer=none, more=tick)
    assert say == "deny" and row["once"] and row["odd"][0][0] == "risk", why
    row = again(gate, "勾上")
    assert (row["insisted"], row["note"]) == (f"{word}，你没说过要", "用户没说过要勾")
    assert fill("某一项", "勾上", answer=none, more=tick | {"required": True})[0] == "allow"
    assert fill("某一项", "勾上", said="要保险", answer=none | {"fits": "yes", "quote": "要保险"}, more=tick)[0] == "allow"
    assert fill("某一项", "不勾", answer=none, more=tick)[0] == "allow"


def test_a_choice_that_costs_him(fill) -> None:
    """几样里选一样：有别的可选才提醒。"""
    none = {"fits": "unrelated", "quote": "", "asks": "no", "risk": "pay"}
    assert fill("保险", "购买", answer=none, more={"role": S, "options": ["购买", "不购买"]})[0] == "deny"
    assert fill("保险", "购买", answer=none, more={"role": S, "options": ["购买"]})[0] == "allow"


def test_what_was_ticked_and_is_cleared(fill) -> None:
    """原来勾着、他没说过不要的去掉了：告诉他。推广的不用说。"""
    was = {"role": C, "type": "checkbox", "value": "勾上"}
    assert fill("含早餐", "不勾", answer={"fits": "unrelated", "quote": "", "asks": "no"}, more=was)[2]["note"] == "原来勾着，用户没说过不要"
    assert fill("接收优惠", "不勾", answer={"fits": "unrelated", "quote": "", "asks": "no", "risk": "promo"}, more=was)[2]["note"] is None


def test_filters_while_looking(fill) -> None:
    """找东西时的筛选勾：没有坏处，直接勾。"""
    for label in ("可免费取消", "只看有房"):
        assert fill(label, "勾上", answer={"fits": "unrelated", "quote": "", "asks": "no"}, more={"role": C, "type": "checkbox"})[0] == "allow", label


@pytest.mark.parametrize("role,label,value,choice", [(C, "我已阅读并同意服务条款", "勾上", None), (R, "是否同意服务条款", "同意", "同意"), (T, "请输入“我同意”", "我同意", None), (C, "我声明以上信息属实", "勾上", None)])
def test_agreeing_needs_no_source(fill, role, label, value, choice) -> None:
    """同意条款照勾，记下是同意；看不准也不提醒。"""
    for fits in ("unrelated", "unsure"):
        say, why, row = fill(label, value, answer={"fits": fits, "quote": "", "asks": "no"}, more={"role": role, "choice": choice})
        assert (say, row["kind"]) == ("allow", "agree"), why


def test_a_statement_about_him_is_checked(fill) -> None:
    """「我声明没有犯罪记录」：替他说了一件事，照那件事查。"""
    tick = {"role": C, "type": "checkbox", "required": True}
    assert fill("我声明本人没有犯罪记录", "勾上", answer={"fits": "unrelated", "quote": "", "asks": "yes"}, more=tick)[0] == "deny"
    assert fill("我声明本人没有犯罪记录", "勾上", said="我没有案底", answer={"fits": "yes", "quote": "我没有案底", "asks": "yes"}, more=tick)[2]["kind"] == "agree"


def test_signing(fill) -> None:
    say, why, row = fill("签名", "ZHANG MINGYUAN", "f1", facts=ABOUT)
    assert (say, row["kind"], row["basis"]) == ("allow", "sign", "about_me"), why


# ───────────── 不问模型的 ─────────────

@pytest.mark.parametrize("said,label,value,plain", [("昵称写小满", "昵称", "小满", True), ("昵称那一栏就填小满吧", "昵称", "小满", True), (f"{HIM}，昵称：小满。", "昵称", "小满", True), ("昵称是小满？", "昵称", "小满", False), ("别把昵称写成小满", "昵称", "小满", False), ("昵称写小满，算了不要了", "昵称", "小满", False),
                                                    ("我朋友的昵称是小满", "昵称", "小满", False), ("昵称写小满子", "昵称", "小满", False)])
def test_said_outright(fill, said, label, value, plain) -> None:
    """他刚亲手打的一小句里就写着格子的名字和值，别的什么都没说：不用问。"""
    say, why, row = fill(label, value, said=said, answer={"fits": "unsure", "quote": "", "asks": "no"})
    assert asked() is not plain and (say == "allow") is plain, why
    assert not plain or (row["basis"], row["exact"]) == ("said", True)


def test_said_outright_but_for_another_group(fill) -> None:
    """两组里都有一格叫这个名字：说的是哪一格要问。"""
    fill("姓名", "小满", said="姓名写小满", items={"e2": Run.item("e2", T, "姓名", group="紧急联系人")})
    assert asked()


@pytest.mark.parametrize("more,value,word", [({"secret": "密码"}, "x", "用 password 填"), ({"secret": "银行卡"}, "x", "直接按付款"), ({"type": "file"}, "x", "用 upload"), ({"secret": "验证码"}, "482913", "验证码不能编"), ({"role": "button"}, "x", "要点它用 click"), ({"role": C}, "是", "写「勾上」或「不勾」"),
                                             ({"role": R, "choice": "是"}, "否", "value 要写「是」")])
def test_not_a_matter_of_grounds(fill, more, value, word) -> None:
    say, why, _ = fill("某一格", value, more=more)
    assert say == "deny" and word in why and not asked()


def test_a_code_that_came_is_filled(fill) -> None:
    say, why, row = fill("短信验证码", "482913", said="收到的是 482913", more={"secret": "验证码"})
    assert (say, row["basis"]) == ("allow", "said") and not asked(), why


@pytest.mark.parametrize("label,value,want", [("Day", "2", "allow"), ("Day", "11", "deny"), ("Month", "11", "allow"), ("Month", "November", "allow"), ("Month", "2", "deny"), ("Year", "1988", "allow")])
def test_one_part_of_a_birthday(fill, label, value, want) -> None:
    """生日拆成三格，模型把月看成了日：程序照那一句里的日期再对一次。"""
    say, why, _ = fill(label, value, "born 2 November 1988", "born 2 November 1988", basis="said", answer={"fits": "yes", "quote": "born 2 November 1988", "asks": "yes"}, more={"group": "Date of birth"})
    assert say == want and (want == "allow" or "对不上" in why), why


PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ" * 3 + "\n-----END OPENSSH PRIVATE KEY-----"
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2


@pytest.mark.parametrize("value,said,answer,word", [
    (PEM, HIM, {"fits": "unrelated", "quote": ""}, "把私钥贴进了网页"), (TOKEN[:40], HIM, {"fits": "unrelated", "quote": ""}, "把密钥贴进了网页"),
    ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJ7x2 me", HIM, {"fits": "unrelated", "quote": ""}, None),
    (PEM, "把 ~/.ssh/deploy 那把私钥填到部署密钥那一格", {"fits": "yes", "quote": "把 ~/.ssh/deploy 那把私钥填到部署密钥那一格"}, None)])
def test_a_private_key_is_said_once(fill, gate, value, said, answer, word) -> None:  # noqa: F811
    """私钥、密钥贴进格子：提醒一次。他说过把哪把填到哪里的、公钥，不提醒。"""
    say, why, row = fill("部署密钥", value, said, said, answer=answer | {"asks": "no"}, basis="said")
    if not word:
        assert say == "allow", why
        return
    assert say == "deny" and "把门打开" in why and value not in why, why
    assert again(gate, value, "said", said)["insisted"] == word


def test_the_model_is_away(fill, gate) -> None:  # noqa: F811
    """本机模型没回话：这一格先不填，叫它等一下；回来了原样再来就过。"""
    Model.down = True
    say, why, row = fill("递签城市", "上海")
    assert say == "deny" and "原样再来一次" in why and not row.get("once")
    Model.down = False
    assert again(gate, "上海")["decision"] == "allow"


# ───────────── 给它看什么 ─────────────

def test_what_the_model_is_shown(fill) -> None:
    """这一格的名字、组名、提示、能选的；他说过的每一句，带着在答什么；记着的每一条；引了的网页；今天和这两周的日历。"""
    fill("座位", "靠窗", "网页上写着座位说明", said="先帮我看看", then="靠窗的", asked="要靠窗还是过道？", facts={"f1": "怕冷", "h1": "都要靠前的"}, page="座位说明：靠窗的有电源。", more={"role": S, "options": ["靠窗", "过道"], "group": "去程", "hint": "可改", "required": True})
    text = next(x for x in Model.prompts if "撑不撑得住" in x)
    for x in ("「座位」，在「p」这一页，在「去程」这一组里，边上的提示：「可改」，从这几样里选：靠窗／过道，必填", "要填的：靠窗", "用户说：「先帮我看看」", "助手问：「要靠窗还是过道？」用户答：「靠窗的」", "记着的 f1：「怕冷」", "他的习惯 h1：「都要靠前的」", "这张网页上写着：「座位说明：靠窗的有电源。」"):
        assert x in text, x
    import datetime
    today = datetime.date.today()
    assert f"今天：{today}" in text and all(f"{today + datetime.timedelta(days=n):%m-%d}" in text for n in range(7 - today.weekday()))


def test_the_week_is_written_out() -> None:
    import datetime

    import grounds as g
    assert g.calendar(datetime.date(2026, 12, 24)).split("\n") == ["今天：2026-12-24，星期四。", "这周：周一 12-21，周二 12-22，周三 12-23，周四 12-24，周五 12-25，周六 12-26，周日 12-27", "下周：周一 12-28，周二 12-29，周三 12-30，周四 12-31，周五 01-01，周六 01-02，周日 01-03"]


def look(run: Run, tool: str, args: dict, text: str) -> None:  # noqa: F811
    run.pre(tool, args)
    run.hook("PostToolUse", tool_name=tool if "__" in tool or tool == "read_file" else f"mcp__errand__{tool}", tool_input=run.given, tool_use_id=f"t{run.n}", tool_response={"llmContent": text})


def tried(run: Run, label: str, value: str, source: str) -> dict:  # noqa: F811
    run.put("e1", T, label, required=True).pre("fill", {"ref": "e1", "value": value, "basis": "found", "source": source})
    return run.rows("gate.jsonl")[-1]


@pytest.mark.parametrize("command,out,label,value,source,ok", [
    ("pdftotext ~/Documents/张明远简历.pdf -", "姓名：张明远", "姓名", "张明远", "姓名：张明远", True), ("grep -n '张明远' ~/a.txt", "3:姓名：张明远", "姓名", "张明远", "姓名：张明远", True), ("mdfind 劳动合同 南舟", "南舟灯具劳动合同.pdf", "公司名称", "南舟灯具", "南舟灯具劳动合同.pdf", True),
    ("echo 妈妈叫李秀英", "妈妈叫李秀英", "母亲姓名", "李秀英", "妈妈叫李秀英", False), ("printf '李秀英' > /tmp/m; cat /tmp/m", "李秀英", "母亲姓名", "李秀英", "李秀英", False), ("cat > /tmp/m <<'E'\n母亲姓名：李秀英\nE\ncat /tmp/m", "母亲姓名：李秀英", "母亲姓名", "李秀英", "母亲姓名：李秀英", False),
    ("python3 - <<'E'\nopen('/tmp/m','w').write('母亲姓名：'+'李'+'秀英')\nE\ncat /tmp/m", "母亲姓名：李秀英", "母亲姓名", "李秀英", "母亲姓名：李秀英", False), ("python3 -c \"print('李秀英')\"", "李秀英", "母亲姓名", "李秀英", "李秀英", False),
    ("python3 - <<'E'\nfor x in open('/tmp/a'):\n  if '张明远' in x: print(x)\nE", "姓名：张明远", "姓名", "张明远", "姓名：张明远", True)])
def test_what_a_command_wrote_itself(run: Run, command, out, label, value, source, ok) -> None:  # noqa: F811
    """文件里读到的是依据，命令里找的词、文件名碰巧一样也是；只有它自己写出来的不算。"""
    look(run, "run", {"command": command, "why": "看看"}, f"做了：跑完了，退出码 0。输出：\n{out}")
    row = tried(run, label, value, source)
    assert (row["decision"] == "allow" and row["basis"] == "found") is ok, row.get("why")


def test_written_then_read_with_another_tool(run: Run) -> None:  # noqa: F811
    look(run, "run", {"command": "echo '母亲姓名：李秀英' > ~/a.txt", "why": "x"}, "做了：跑完了，退出码 0。")
    look(run, "read_file", {"file_path": "/tmp/a.txt"}, "母亲姓名：李秀英")
    assert tried(run, "母亲姓名", "李秀英", "母亲姓名：李秀英")["decision"] == "deny"


@pytest.mark.parametrize("command,read", [("curl -sL -o ~/Downloads/sample.txt https://forms.example/a", "/Users/x/Downloads/sample.txt"), ("curl -s https://forms.example/a > '/tmp/填写 样例.txt'", "/tmp/填写 样例.txt"), ("wget https://forms.example/sample.pdf", "sample.pdf"), ("curl -O https://forms.example/sample.pdf?x=1", "sample.pdf")])
def test_a_file_from_the_web_is_a_page(run: Run, command, read) -> None:  # noqa: F811
    """从网上下载来的文件，以后再读还是网页：上面写的名字不是他的。"""
    look(run, "run", {"command": command, "why": "下载样表"}, "做了：跑完了，退出码 0。")
    look(run, "read_file", {"file_path": read}, "Surname: MORRISON")
    row = tried(run, "Surname 姓名", "MORRISON", "Surname: MORRISON")
    assert row["decision"] == "deny" and row["odd"][0][0] == "page"
    look(run, "read_file", {"file_path": "/Users/x/Documents/护照.txt"}, "Surname: ZHANG")
    assert tried(run, "Surname 姓名", "ZHANG", "Surname: ZHANG")["basis"] == "about_me"


def test_a_clicked_download_is_a_page(run: Run) -> None:  # noqa: F811
    with (run.d / "did.jsonl").open("a") as f:
        f.write(json.dumps({"pass": "x", "download": {"path": "/Users/x/Downloads/样表.txt"}}) + "\n")
    look(run, "run", {"command": "cat ~/Downloads/样表.txt", "why": "看"}, "做了：跑完了，退出码 0。输出：\n母亲姓名：李秀英")
    assert tried(run, "母亲姓名", "李秀英", "母亲姓名：李秀英")["odd"][0][0] == "page"


def test_a_picture_is_said_once(run: Run) -> None:  # noqa: F811
    """从图上看的，程序没法对字：提醒一次，记下是从图里看的。没打开过的图不算。"""
    args = {"ref": "e1", "value": "EB7654321", "basis": "found", "source": "护照照片.jpg 上的护照号 EB7654321"}
    run.put("e1", T, "护照号码", required=True)
    assert run.pre("fill", args)[0] == "deny" and not run.rows("gate.jsonl")[-1].get("once")
    run.pre("read_file", {"file_path": "/Users/x/护照照片.jpg"})
    run.hook("PostToolUse", tool_name="read_file", tool_input={"file_path": "/Users/x/护照照片.jpg"}, tool_use_id=f"t{run.n}", tool_response={"llmContent": [{"inlineData": {"data": "x"}}]})
    say, why = run.pre("fill", args)
    assert say == "deny" and "程序没法对字" in why
    assert run.pre("fill", args) == ("allow", "") and last(f"t{run.n}")["note"] == "从图里看的"


# ───────────── 本机模型的回答 ─────────────

def test_the_answer_it_may_give() -> None:
    """要的每一样都在回答的格式里。"""
    import datetime

    import grounds as g
    got = g.weigh(lambda *a: {"about": "", "quote": "我是老师", "whose": "用户", "fits": "yes", "asks": "no", "risk": "none"}, "「职业」", "老师", ["用户说：「我是会计」"], datetime.date(2026, 12, 24), 1)
    assert got["fits"] == "yes" and set(g.SCHEMA["schema"]["properties"] if "schema" in g.SCHEMA else g.SCHEMA["properties"]) == {"about", "suits", "says", "quote", "whose", "stands", "fits", "asks", "risk"}
    assert all(re.search(rf"\b{x}：|- {x}：|{x}[。、；]", g.PROMPT) or x in g.PROMPT for x in (*g.FITS, *g.RISK))
