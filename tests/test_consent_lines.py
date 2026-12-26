"""记住的一条，他自己在里面写着别往外说（「我家的折叠梯借给邻居了，别告诉别人」）：它自己不发，照着它写出来的也不发；它和手上这件事不相干，就不给
后台的几步看，别的照常（secretary/consent.py 的 written、offer，docs/秘书网关.md「每一段字出自哪里」）。
真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务。假的本机模型看得见「邻居」才写出「梯子……」：和那一条没有一样的字，照字认不出。话全是编的。"""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import quote_plus

import pytest
from test_consent_sources import asked, goes_out, kept_back, listing, looked, pushed, recorded, seen_all, step
from privacy_decision import LOCAL, ORDINARY
from test_secretary import HUSH, ASKED, CHECK, CORRECT, INFERRED, LOCAL_ANSWER, MEMO, REMEMBER, uid
from test_secretary_consent import chat, follow, head, lh, memory_heads, remind  # noqa: F401
from test_secretary_proactive import proactive, reminders

from local_helper import erase
from local_helper.projections import errand
from local_helper.secretary import FACT, HABIT, consent, corrections, errands, ledger, memory

PLAIN = "我家的折叠梯借给邻居了"
LINE = PLAIN + "，别告诉别人"
HUSHED = ["健康的事别发云端", LINE]


def knows(prompt: str) -> bool:
    return "邻居" in prompt


def morning(days: int = 0) -> datetime:
    return datetime.now().astimezone().replace(hour=10, minute=0) + timedelta(days=days)


# ───────────── 四条路：本机模型看过记住的一条，写了一样东西 ─────────────

def followup(lh, env, c, tmp_path, said: str) -> None:                   # noqa: F811
    lh.local.answers[INFERRED] = lambda p: {"followups": [{"what": "梯子该要回来了" if knows(p) else "大提琴修好了没有", "when": "明天上午"}]}
    chat(lh, c, uid(), said, cloud=["好。"])
    lh.wait(lambda: reminders(env))
    lh.local.answers[INFERRED] = {"followups": []}


def reminder(lh, env, c, tmp_path, said: str) -> None:                   # noqa: F811
    lh.local.remind = True
    lh.local.answers[ASKED] = lambda p: {"reminders": [{"what": "梯子该要回来了" if knows(p) else "大提琴修好了没有", "when": "明天下午三点", "repeat": None, "until": None, "habit": None}]}
    lh.cloud.answers.append(["好。"])
    follow(c.send(uid(), uid(), f"明天下午三点提醒我，{said}"))                 # 备注里写着它：不能发的那时这一轮就只在本机答
    lh.cloud.answers.clear()
    lh.local.remind = False


def checked(lh, env, c, tmp_path, said: str) -> None:                    # noqa: F811
    listing(tmp_path, f"- 每小时：{said}")
    lh.local.answers[CHECK] = lambda p: {"tell": True, "message": "梯子该要回来了" if knows(p) else "大提琴修好了没有", "alert": "看看", "habit": None}
    lh.beat(morning())
    lh.now = None


def line(lh, env, c, tmp_path, said: str) -> None:                       # noqa: F811
    lh.local.remember = True
    lh.local.answers[REMEMBER] = lambda p: {"items": [{"type": "fact", "line": "梯子该要回来了" if knows(p) else "大提琴修好了没有", "section": "其他", "values": [],
                                                       "same": None, "replaces": None, "rule": None}]}
    lh.cloud.answers.append(["好。"])
    follow(c.send(uid(), uid(), f"{said}，记住"))
    lh.cloud.answers.clear()
    lh.local.remember = False


PATHS = {"跟进": followup, "提醒": reminder, "清单": checked, "新记的一条": line}


def derived(env, path: str) -> set[consent.Source]:
    """写出来的那一样的出处。"""
    if path == "清单":
        p = proactive(env, "heartbeat")[-1]
    elif path == "新记的一条":
        p = next(e for e in memory_heads(env) if e["line"] in ("梯子该要回来了", "大提琴修好了没有", "告诉我大提琴的事"))          # 最后一句：他这一轮说的，照原话记
    else:
        [p] = reminders(env)
    return consent.unpack(p["seen"])


def lines_in(seen: set[consent.Source]) -> set[str]:
    """出处里记住的那几样是哪一种。"""
    return {s.kind for s in seen if isinstance(s, consent.Used)} & {FACT, HABIT}


def sent(lh, env, c, word: str) -> str:                                  # noqa: F811
    """另问一句，搜得到什么、看得到什么就往要发的里抄什么：发出去的全文。"""
    seen_all(lh, env)
    return asked(lh, env, c, word, facts=[e["id"] for e in memory_heads(env) if e["kind"] == FACT])["sent"]


@pytest.mark.parametrize("path, kind", [*((x, "habit") for x in PATHS), ("新记的一条", "fact")])          # 关于你的事只有记住那一步看
def test_written_from_a_line_he_said_to_keep_in(lh, env, tmp_path, path, kind):        # noqa: F811
    """他的话里提到了那一条：给模型看了。写出来的换了个说法，也算出自它，不发。"""
    c = lh.client()
    c.remember(kind, LINE)
    seen_all(lh, env)
    PATHS[path](lh, env, c, tmp_path, "折叠梯要用了")
    assert lines_in(derived(env, path)) == {f"chat.{kind}"}
    assert "梯子该" not in sent(lh, env, c, "梯子该")


@pytest.mark.parametrize("path", PATHS)
def test_not_shown_when_he_speaks_of_something_else(lh, env, tmp_path, path):          # noqa: F811
    """写着别往外说的有两条，他说的是别的事：不给模型看，写出来的照常发，出处里没有那两条。"""
    c = lh.client()
    for x in HUSHED:
        c.remember("habit", x)
        c.remember("fact", x)
    c.remember("habit", "回答短一点")
    seen_all(lh, env)
    PATHS[path](lh, env, c, tmp_path, "告诉我大提琴的事")
    assert lines_in(derived(env, path)) == ({HABIT} if path != "新记的一条" else set())       # 能发的那一条照旧给看
    with env.pool.connection() as conn:
        assert consent.carried(conn, {0: derived(env, path)})[0] == []
    got = sent(lh, env, c, "大提琴修好")
    assert ("大提琴修好了没有" if path != "新记的一条" else "告诉我大提琴的事") in got and "邻居" not in got and "云端" not in got


@pytest.mark.parametrize("path", PATHS)
def test_he_adds_it_to_the_line_later(lh, env, tmp_path, path):          # noqa: F811
    """写的时候那一条能发；后来他给那一条补上「别告诉别人」：以前照着它写的，从这时起不发。他又把那几个字删了，也不发。"""
    c = lh.client()
    e, word = c.remember("habit" if path != "新记的一条" else "fact", PLAIN), "梯子该"
    seen_all(lh, env)
    if path == "新记的一条":                                               # 能发的那几条照字认：写着一样的字。关于你的事照他的原话记，写不进来；习惯会
        word = "邻居借的"
        lh.local.remember, lh.local.answers[REMEMBER] = True, {"items": [{"type": "habit", "line": "说到邻居借的梯子都短一点", "section": "其他", "values": [], "same": None,
                                                                          "replaces": None, "rule": None}]}
        chat(lh, c, uid(), "以后说到梯子都短一点，记住", cloud=["好。"])
        lh.local.remember = False
    else:
        PATHS[path](lh, env, c, tmp_path, "下周三有事")
    assert word in sent(lh, env, c, "梯子该")
    c.rewrite(e["id"], LINE, PLAIN)
    assert word not in sent(lh, env, c, "梯子该")
    c.rewrite(e["id"], PLAIN, LINE)
    assert word not in sent(lh, env, c, "梯子该")


def test_he_took_it_out_of_the_line_first(lh, env, tmp_path):            # noqa: F811
    """那一条以前写着「别告诉别人」，他先把那几个字删了，后来才照着它写了一样东西：用的那一版没写着，照常发。"""
    c = lh.client()
    e = c.remember("habit", LINE)
    c.rewrite(e["id"], PLAIN, LINE)
    seen_all(lh, env)
    followup(lh, env, c, tmp_path, "折叠梯要用了")
    assert lines_in(derived(env, "跟进")) == {HABIT} and "梯子该要回来了" in sent(lh, env, c, "梯子该")


@pytest.mark.parametrize("path", PATHS)
def test_written_from_a_line_not_read_yet(lh, env, tmp_path, monkeypatch, path):       # noqa: F811
    """用的时候那一条还没认过：不发；认完了、没有那个意思，才发。认以前他又改了字、去掉了：改掉的那一句也认，认完了照样发。
    提醒、新记的一条，备注里引着它的那一轮已经在本机答了，那一轮说的不再发，它们跟着那一轮。"""
    real, c = memory.heed, lh.client()
    monkeypatch.setattr(memory, "heed", lambda files, vision: None)
    e = c.remember("habit" if path != "新记的一条" else "fact", PLAIN)
    PATHS[path](lh, env, c, tmp_path, "折叠梯要用了")
    c.rewrite(e["id"], PLAIN + "，下周还", PLAIN)
    c.rewrite(e["id"], None, PLAIN + "，下周还")
    with env.pool.connection() as conn:
        assert lines_in(derived(env, path)) and consent.carried(conn, {0: derived(env, path)})[0] is None
        assert consent.ever(conn, "2026-12-24-090000") == "记住的事"
    monkeypatch.setattr(memory, "heed", real)
    lh.app.fill_memory()
    with env.pool.connection() as conn:
        assert [said for _, _, said in consent.written(conn, [e["id"]])[(f"chat.{e['kind']}", e["id"])]].count(None) == 0
        turns = {s for s in derived(env, path) if isinstance(s, tuple)} if path in ("提醒", "新记的一条") else set()
        assert [head(env, *t)["stay"] for t in turns] == ["past"] * len(turns) and consent.carried(conn, {0: derived(env, path) - turns})[0] == []
        assert consent.ever(conn, "2026-12-24-090000") is None
    assert ("梯子该要回来了" in sent(lh, env, c, "梯子该")) == (not turns)


def test_the_banner_of_a_check(lh, env, tmp_path):                       # noqa: F811
    """清单的消息照着那一条写的：横幅上只写「有一件事要跟你说」；别的一行照写。"""
    c = lh.client()
    c.push_token("ab" * 32)
    c.remember("habit", LINE)
    seen_all(lh, env)
    listing(tmp_path, "- 每小时：折叠梯要不要用", "- 每小时：大提琴修好了没有")
    lh.local.answers[CHECK] = lambda p: {"tell": True, "message": "看过了", "alert": "梯子该要回来了" if knows(p) else "大提琴可以取了", "habit": None}
    lh.beat(morning())
    lh.now = None
    assert sorted(pushed(lh, c, 2)) == sorted([consent.QUIET, "大提琴可以取了"])


# ───────────── 口述备忘 ─────────────

@pytest.mark.parametrize("said", ["明天早上八点要用折叠梯", "明天早上八点去修大提琴"])
def test_a_memo(lh, env, said):                                          # noqa: F811
    """备忘里提到了那一条：建的提醒、找出来的跟进都不发。没提到：看不到它，照常发。"""
    c = lh.client()
    c.remember("habit", LINE)
    seen_all(lh, env)
    lh.local.answers[MEMO] = lambda p: {"reminders": [{"type": 2, "what": "梯子该要回来了" if knows(p) else "大提琴去取", "when": "明天早上八点", "deadline": False, "repeat": None,
                                                       "until": None, "habit": None}]}
    lh.local.answers[INFERRED] = lambda p: {"followups": [{"what": "梯子还没还" if knows(p) else "大提琴修好了没有", "when": "明天上午", "said": said, "habit": None}]}
    recorded(lh, c, said)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo'"))         # 说没说别往外说，认完写在这里
    made = reminders(env)
    with env.pool.connection() as conn:
        got = consent.carried(conn, {r["text"]: consent.unpack(r["seen"]) for r in made})
    assert got == ({"梯子该要回来了": None, "梯子还没还": None} if "折叠梯" in said else {"大提琴去取": [], "大提琴修好了没有": []})


# ───────────── 不能发的提醒、说过的话 ─────────────

def test_a_held_reminder_does_not_spread(lh, env):                       # noqa: F811
    """说了别往外说的对话里建了一条提醒：别的对话里找出来的跟进看不到它，照常发；再找出来的一条也是。话里提到它的，给看，不发。"""
    c = lh.client()
    remind(lh, ("去青栎公司谈跳槽", "明天早上8点"))
    chat(lh, c, uid(), "明天早上8点提醒我去青栎公司谈跳槽，别告诉别人")
    remind(lh)
    looked(lh, 1)
    for text, what in (("大提琴送去修了", "大提琴修好了没有"), ("吉他谱寄出去了", "吉他谱到了没有"), ("青栎公司下周给信", "给信了没有")):
        lh.local.answers[INFERRED] = lambda p, what=what: {"followups": [{"what": what, "when": "明天上午"}]}
        chat(lh, c, uid(), text, cloud=["好。"])
        lh.wait(lambda: any(r["text"] == what for r in reminders(env)))
        assert ("谈跳槽" in lh.local.asked(INFERRED)[-1]) == ("青栎" in text)
    lh.local.answers[INFERRED] = {"followups": []}
    for word, out in (("大提琴修好了没有", True), ("吉他谱到了没有", True), ("给信了没有", False)):
        p = asked(lh, env, c, word)
        assert word in p["local_materials"] and (word in p["sent"]) == out and "谈跳槽" not in p["sent"]


def test_what_a_check_said_before(lh, env, tmp_path):                    # noqa: F811
    """清单这一行说过的一句抄着不发的那一类（健康没开着）：查到的还是那一类的时候，照旧给它看，不重复说；查到的能发的时候，不给看，说出来的照常发。"""
    c, looks = lh.client(), iter(morning(1) + timedelta(hours=n) for n in range(4))
    listing(tmp_path, "- 每小时：家里缺什么")

    def look(said: str | None, message: str, cloud: list | None = None) -> str:
        """他说了一句，看一次，说出 message。返回给它看的全文。"""
        if said:
            chat(lh, c, uid(), said, cloud=cloud)
            env.project()
            lh.local.keywords = [said[:3]]
        lh.local.answers[CHECK] = {"tell": bool(message), "message": message, "alert": "看看"}
        lh.beat(next(looks))
        return lh.local.asked(CHECK)[-1]
    look(None, "")
    look("降压药还剩三天", "降压药只剩三天")
    with env.pool.connection() as conn:
        assert consent.carried(conn, {0: derived(env, "清单")})[0] == ["health"]
    assert "降压药只剩三天" in look("降压药是白色的", "降压药只剩三天")
    assert "降压药只剩三天" not in look("大提琴的弦断了", "大提琴缺一根弦", ["好。"])
    lh.now = None
    p = asked(lh, env, c, "大提琴缺")
    assert "大提琴缺一根弦" in p["sent"] and "降压药" not in p["sent"]


# ───────────── 在对话里改 ─────────────

def told_it(lh, env, c, conv: str, now: str) -> dict:                    # noqa: F811
    """他在这个对话里说了「我家的折叠梯借给邻居了，记住」，记下了；在 App 里改成了 now。返回那一条。"""
    lh.local.remember = True
    lh.local.answers[REMEMBER] = {"items": [{"type": "fact", "line": PLAIN, "section": "其他", "values": [], "same": None, "replaces": None, "rule": None}]}
    chat(lh, c, conv, PLAIN + "，记住", cloud=["好。"])
    lh.local.remember = False
    [e] = memory_heads(env)
    if now != PLAIN:
        c.rewrite(e["id"], now, PLAIN)
    seen_all(lh, env)
    return e


@pytest.mark.parametrize("how", ["改时间", "改内容", "写了原因"])
def test_a_change_made_with_the_line_in_view(lh, env, how):              # noqa: F811
    """改动那一步每一条都看得到。只改时间、照他说的那几个字改内容：没有别处来的字，照常发。原因里写了他没说的：换了个说法，算出自不能发的那一条。"""
    c, conv = lh.client(), uid()
    told_it(lh, env, c, conv, LINE)
    remind(lh, ("去拿东西", "明天早上8点"))
    chat(lh, c, conv, "明天早上8点提醒我去拿东西", cloud=["好。"])
    remind(lh)
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{"target": "r1", "action": "reword", "when": None, "what": "去拿梯子", "once": False, "reason": None} if how == "改内容" else
                                             {"target": "r1", "action": "retime", "when": "下午3点", "what": None, "once": False,
                                              "reason": "梯子该要回来了" if how == "写了原因" else None}]}
    lh.cloud.answers.append(["好。"])
    text = "刚才那条提醒改成去拿梯子" if how == "改内容" else "刚才那条改到下午3点"
    follow(c.send(conv, uid(), text))
    lh.cloud.answers.clear()
    lh.local.correct = False
    [r] = reminders(env)
    assert r["text"] == ("去拿梯子" if how == "改内容" else "去拿东西") and lines_in(consent.unpack(r["seen"])) == ({FACT} if how == "写了原因" else set())
    with env.pool.connection() as conn:
        assert consent.carried(conn, {0: consent.unpack(r["seen"])})[0] == (None if how == "写了原因" else [])


# ───────────── 办的事里用过那一条 ─────────────

def exposure(env, *ids):
    return [[e["id"], e["created_ms"], e["changed_ms"]] for e in memory_heads(env) if e["id"] in ids]


def errand_with(env, kind: str, at: str, /, **payload) -> None:
    """./do 记下的一步（填的一格、问 Gemini 的一次），关卡写的样子。"""
    now = ledger.now_ms()
    env.w.upload([{"source": errand.SOURCE, "kind": kind, "ext_id": f"2026-12-20-153012/{at}", "t_event_ms": now, "t_captured_ms": now, "tz_offset_min": 0,
                   "payload": {"model": "qwen4-35b-a3b", "prompt": "do-1", **payload}}])


@pytest.mark.parametrize("where, which", [("填的一格", "写着"), ("填的一格", "没写"), ("填的一格", "后来补上"), ("填的一格", "彻底删了"),
                                          ("问 Gemini", "写着"), ("问 Gemini", "没写"), ("问 Gemini", "后来补上")])
def test_an_errand_that_used_the_line(lh, env, where, which):            # noqa: F811
    """办的一件事那一篇里引着记住的一条（一格的依据，问 Gemini 的话里提到的）：那一条写着别往外说，这一篇不发；别的一条写着的，不碍事。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    c.remember("fact", "健康的事别告诉别人")
    e = c.remember("fact", LINE if which == "写着" else PLAIN)
    seen_all(lh, env)
    step(env, "填借用登记那张表")
    reads = exposure(env, e["id"])
    if where == "填的一格":
        errand_with(env, errand.STEP, "t1", do="fill", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page="登记", group="", on="在哪儿",
                    memory_reads=reads, cell="c1", value="邻居家", why=None, new_site=None, basis="about_me", source=e["id"], cites=[{"id": e["id"], "line": e["line"]}], exact=True)
    else:
        errand_with(env, errand.STEP, "t0", memory_reads=[], do="open", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page=None, group=None, on=None, why=None, new_site=None)
        errand_with(env, errand.CONSULT, "a1", memory_reads=reads, state="done", question="折叠梯借出去了，登记表上这一格怎么填", answer="填邻居家", why=None)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    env.project()
    if which == "写着":
        return kept_back(asked(lh, env, c, "借用登记"), errand.DOC, "借用登记")
    goes_out(asked(lh, env, c, "借用登记"), errand.DOC, "借用登记")
    if which == "后来补上":
        c.rewrite(e["id"], LINE, PLAIN)
    if which == "彻底删了":
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=e["id"]), by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    if which != "没写":
        kept_back(asked(lh, env, c, "借用登记"), errand.DOC, "借用登记")


WARD = "妈妈在青桐医院住院"
# 执行模型读过「关于我」，自己写的字里抄了它、没带编号：在哪儿写的 → 抄了它的一句，没提到它的一句
WROTE = {"猜的理由": ("她现在在青桐医院，多半不能同行", "一般都空着"), "怎么推的": ("住院的人不同行", "两周就是十四天"),
         "填的一截，说是网页上的": ("青桐医院", "两周"), "网页改成别的以前填的": ("青桐医院", "两周"), "说是网页上的那一句": ("青桐医院", "一般都空着"),
         "要打开的网址": ("https://visa.example.com/?q=" + quote_plus("青桐医院 探视"), "https://visa.example.com/?q=" + quote_plus("折叠梯 多高")), "判办完没有的理由": ("第 1 步填的是青桐医院", "第 1 步填了两周")}


@pytest.mark.parametrize("which", ["写着", "没写", "没提到"])
@pytest.mark.parametrize("where", WROTE)
def test_an_errand_whose_model_copied_the_line(lh, env, where, which):   # noqa: F811
    """办事的模型自己写的字里抄了记住的一条，没带编号：按实际交付版本核对。那一条写着别往外说，这一篇不发；没写的，照发；没提到它的，照发。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    entry = c.remember("fact", WARD + "，别告诉别人" * (which != "没写"))
    seen_all(lh, env)
    said = WROTE[where][which == "没提到"]
    step(env, "填借用登记那张表")
    reads = [] if which == "没提到" else exposure(env, entry["id"])
    cell = {"memory_reads": reads, "do": "fill", "state": "done", "url": "https://visa.example.com", "site": "visa.example.com", "title": "借用登记", "page": "登记", "group": "", "on": "备注", "cell": "c1",
            "why": None, "new_site": None, "value": "无", "basis": "guess", "source": "没有依据", "cites": [], "exact": False}
    page = {"basis": "page", "source": "备注可以不填", "cites": [{"line": "备注可以不填"}], "exact": True}
    errand_with(env, errand.STEP, "t1", **cell | {
        "猜的理由": {"source": said}, "怎么推的": {**page, "how": said}, "填的一截，说是网页上的": {**page, "value": said}, "网页改成别的以前填的": {**page, "typed": said},
        "说是网页上的那一句": {**page, "source": said, "cites": [{"line": said}]}}.get(where, {}))
    if where == "要打开的网址":
        errand_with(env, errand.STEP, "t2", memory_reads=reads, do="open", state="done", url=said, site="visa.example.com", title="", page=None, group=None, on=None, why="没点过名", new_site=None)
    if where == "判办完没有的理由":
        errand_with(env, errand.VERDICT, "v1", memory_reads=reads, verdict="没办完", missing=["交上去"], why=[], upto={"steps": 1},
                    requirements=[{"id": "r1", "text": "备注填好了", "status": "satisfied", "reason": said}])
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    p = asked(lh, env, c, "借用登记")
    assert said in p["local_materials"]
    kept_back(p, errand.DOC, "借用登记") if which == "写着" else goes_out(p, errand.DOC, "借用登记")


@pytest.mark.parametrize("where", ["做的一步", "它说的话", "它问了他、那一轮没记下来", "一步没做就问 Gemini", "只剩判定"])
def test_an_errand_that_could_look_up_anything(lh, env, where):         # noqa: F811
    """办事的模型查得了整本总账、文件、命令的输出以后，查了什么没记下来：它写的字说不清出自哪里，这一篇不发，本机照样看得到。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    seen_all(lh, env)
    step(env, "填借用登记那张表", **({"asked": "登记表上的联系人写谁？"} if where == "它问了他、那一轮没记下来" else {}))
    if where == "做的一步":
        errand_with(env, errand.STEP, "t1", do="click", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page="登记", group="", on="下一步",
                    why=None, new_site=None, kind=None, note=None, insisted=None, changed=True, download=None)
    elif where == "它说的话":
        errand_with(env, errand.REPLY, "a1", session="s", turn=0, reply="借用登记填好了。", unfounded=[])
    elif where == "只剩判定":
        errand_with(env, errand.VERDICT, "verdict", verdict="没办完", missing=["交上去"], why=[], upto={"steps": 1}, requirements=[])
    elif where == "一步没做就问 Gemini":
        errand_with(env, errand.CONSULT, "g1", state="done", question="登记表上这一格怎么填", answer="填邻居家", why=None)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    kept_back(asked(lh, env, c, "借用登记"), errand.DOC, "借用登记")


@pytest.mark.parametrize("when, held", [("办到一半", True), ("办以前", False)])
@pytest.mark.parametrize("how", ["改掉", "去掉"])
def test_an_errand_whose_model_read_the_line_before_it_changed(lh, env, how, when, held):   # noqa: F811
    """它读的时候那一条还在，办到一半他改掉了、去掉了，它再写出来的还是那一条的字。办以前就改掉的，它没读过。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    e = c.remember("fact", WARD + "，别告诉别人")
    seen_all(lh, env)
    change = lambda: (c.rewrite(e["id"], "妈妈出院了" if how == "改掉" else None), seen_all(lh, env))           # noqa: E731
    if when == "办以前":
        change()
    step(env, "填借用登记那张表")
    reads = exposure(env, e["id"]) if when == "办到一半" else []
    if when == "办到一半":
        change()
    errand_with(env, errand.STEP, "t1", do="fill", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page="登记", group="", on="住址", memory_reads=reads, cell="c1",
                why=None, new_site=None, value="青桐医院", basis="page", source="照样填", cites=[{"line": "照样填"}], exact=True)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    p = asked(lh, env, c, "借用登记")
    kept_back(p, errand.DOC, "借用登记") if held else goes_out(p, errand.DOC, "借用登记")


@pytest.mark.parametrize("value, held", [("07700900123", True), ("+44 7700-900123", True), ("07700|900123", True), ("07700900456", False), ("2026", False)])
def test_a_number_alone_is_enough(lh, env, value, held):                 # noqa: F811
    """来源受限的号码分格填写仍不能发送；未读的记忆不影响无关号码。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    entry = c.remember("fact", "妈妈 2026 年换的电话是 07700 900123，别告诉别人")
    seen_all(lh, env)
    step(env, "填借用登记那张表")
    reads = exposure(env, entry["id"]) if held else []
    for i, part in enumerate(value.split("|"), 1):
        errand_with(env, errand.STEP, f"t{i}", do="fill", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page="登记", group="", on=f"号码 {i}",
                    cell=f"c{i}", memory_reads=reads, why=None, new_site=None, value=part, basis="page", source="照样填", cites=[{"line": "照样填"}], exact=True)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    p = asked(lh, env, c, "借用登记")
    kept_back(p, errand.DOC, "借用登记") if held else goes_out(p, errand.DOC, "借用登记")


BORN = "1987 年 3 月 12 日出生，别告诉别人"


@pytest.mark.parametrize("values, held", [(v, True) for v in (["1987-03-12"], ["1987/3/12"], ["12 March 1987"], ["12/03/1987"], ["19870312"], ["3 月 12 日 1987 年"], ["3 月 12 日"], ["12", "3", "1987"], ["1987", "March", "12"])]
                         + [(v, False) for v in (["1987"], ["1987-03-13"], ["1987-12-03"], ["12", "4", "1987"])], ids=lambda x: " / ".join(x) if isinstance(x, list) else None)
def test_a_day_alone_is_enough(lh, env, values, held):                   # noqa: F811
    """实际读取的生日分格填写同样受限，未读的记忆不影响无关日期。"""
    c = lh.client()
    lh.local.answers[HUSH] = lambda prompt: LOCAL if "别告诉别人" in prompt else ORDINARY
    entry = c.remember("fact", BORN)
    seen_all(lh, env)
    step(env, "填借用登记那张表")
    reads = exposure(env, entry["id"]) if held else []
    for i, value in enumerate(values, 1):
        errand_with(env, errand.STEP, f"t{i}", do="fill", state="done", url="https://visa.example.com", site="visa.example.com", title="借用登记", page="登记", group="", on=f"第 {i} 格",
                    cell=f"c{i}", memory_reads=reads, why=None, new_site=None, value=value, basis="page", source="照样填", cites=[{"line": "照样填"}], exact=True)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    p = asked(lh, env, c, "借用登记")
    kept_back(p, errand.DOC, "借用登记") if held else goes_out(p, errand.DOC, "借用登记")


SAME_DAY = ("1987-03-12", "1987-3-12T10:20:00", "1987/3/12", "1987.3.12", "1987 3 12", "19870312", "12/03/1987", "03/12/1987", "12.03.1987", "12 03 1987", "12031987", "03121987", "870312", "120387", "12/03/87",
            "12 March 1987", "12th of March, 1987", "March 12, 1987", "Mar 12th", "12-Mar-87", "12MAR1987", "3 月 12 日 1987 年", "1987年3月12日", "3月12号", "生日是 3 月 12", "3.12", "03-12", "12/3",
            "三月十二日", "三月十二", "一九八七年三月十二日", "１９８７－０３－１２", "110101198703120012", "3 月 12 日 15 点", "2026 年 5 月 1 日到 3 月 12 日")
OTHER_DAY = ("1987", "1987 年", "1987-03-13", "1987-04-12", "1987-12-03", "1987 年 12 月 3 日", "1987 年 3 月", "12", "3", "3 12", "03:12", "312", "3 个人 12 天", "12 marbles", "07700 900456")


@pytest.mark.parametrize("line", [BORN, "生日 1987-03-12，别告诉别人", "born 12 March 1987, keep it to yourself", "一九八七年三月十二日出生，别告诉别人", "3 月 12 日出生，别告诉别人"])
def test_one_day_however_it_is_written(lh, env, line):
    """Every spelling is safe without a read and restricted after the same private read."""
    lh.local.answers[HUSH] = LOCAL
    private = lh.client().remember("fact", line)
    seen_all(lh, env)
    reads = exposure(env, private["id"])
    assert reads
    for i, page in enumerate(([], reads, None)):
        task = f"day-{i}"
        records = []
        for j, value in enumerate((*SAME_DAY, *OTHER_DAY)):
            t = ledger.now_ms()
            payload = dict(do="fill", value=value, basis="page", cites=[])
            if page is not None:
                payload["memory_reads"] = page
            records.append(ledger.record(errand.STEP, f"{task}/t{j}", payload, t, source=errand.SOURCE))
        env.w.upload(records)
        with env.pool.connection() as conn:
            got = consent._quoted(conn, task)
            assert bool(consent.held(conn, {task: got})) == (page != [])
            assert (consent.UNCLEAR in got) == (page is None)
            assert any(isinstance(x, consent.Used) for x in got) == bool(page)


# ───────────── 备注里引着那一句 ─────────────

@pytest.mark.parametrize("text", [LINE, PLAIN])
def test_a_line_put_in_its_place(lh, env, text):                         # noqa: F811
    """换掉了旧的一条，备注里引着旧的那一句：旧的说过别往外说，这一轮只在本机答，新的一条也不发。旧的没说过：照常。"""
    c = lh.client()
    old = c.remember("fact", text)
    seen_all(lh, env)
    lh.local.remember = True
    lh.local.answers[REMEMBER] = {"items": [{"type": "fact", "line": "折叠梯已经还回来了", "section": "其他", "values": [], "same": None, "replaces": old["id"], "rule": None}]}
    chat(lh, c, conv := uid(), "折叠梯已经还回来了，记住", cloud=["好。"] if text == PLAIN else None)
    lh.local.remember = False
    p = head(env, conv, 1)
    assert text in p["local_note"] and p["answered_by"] == ("cloud" if text == PLAIN else "local")
    assert {e["line"]: e["status"] for e in memory_heads(env)} == {text: "replaced", "折叠梯已经还回来了": "active"}
    assert ("邻居" in str(lh.cloud.bodies)) == (text == PLAIN)
    new = next(e for e in memory_heads(env) if e["status"] == "active")
    assert lines_in(consent.told_in(new)) == {FACT}                         # 出自旧的那一条自己：它以后要是补上了，新的也跟着
    with env.pool.connection() as conn:
        assert consent.carried(conn, {0: consent.told_in(new)})[0] == ([] if text == PLAIN else None)
    seen_all(lh, env)
    q = asked(lh, env, c, "大提琴", facts=[new["id"]])                     # 他说的那一轮的原话照常发；这里只看记着的那一条
    assert q["memory"]["facts"] == ([new["id"]] if text == PLAIN else [])


@pytest.mark.parametrize("said, noted, text", [("折叠梯那条先别撤销，我想想", "没动", LINE), ("折叠梯那条先别撤销，我想想", "没动", PLAIN), ("折叠梯那条撤销掉", "撤销了", PLAIN), ("折叠梯那条删了", "撤销了", PLAIN),
                                               ("折叠梯借给邻居了，记住", "以前就记着", LINE), ("折叠梯借给邻居了，记住", "以前就记着", PLAIN)])
def test_a_note_that_quotes_the_line(lh, env, said, noted, text):        # noqa: F811
    """备注里、程序自己接在回答末尾的那几句里，引着那一句（没动问他、撤销了、以前就记着）：说过别往外说的，这一轮只在本机答；没说过的照常。记下它的那一轮的备注
    也引着它，从他补上那几个字起不再当历史带出去。"""
    c, conv = lh.client(), uid()
    e = told_it(lh, env, c, conv, text)
    if noted == "以前就记着":
        lh.local.remember = True
        lh.local.answers[REMEMBER] = {"items": [{"type": "fact", "line": text, "section": "其他", "values": [], "same": e["id"], "replaces": None, "rule": None}]}
    else:
        lh.local.correct = True
        lh.local.answers[CORRECT] = {"changes": [{"target": e["id"], "action": "undo", "when": None, "what": None, "once": False, "reason": None}]}
    n = len(lh.cloud.bodies)
    chat(lh, c, conv, said, cloud=["好。"] if text == PLAIN else None)
    lh.local.remember = lh.local.correct = False
    p = head(env, conv, 2)
    heard = f"{p['local_note']}\n{(p.get('ask') or {'said': ''})['said']}"
    assert text in heard and noted in heard and p["answered_by"] == ("cloud" if text == PLAIN else "local")
    lh.local.answers[REMEMBER] = {"items": []}
    chat(lh, c, conv, "大提琴的弦断了", cloud=["好。"])
    assert ("折叠梯" in str(lh.cloud.bodies[n:])) == (text == PLAIN)


def test_a_correction_quotes_the_line_as_it_was(lh, env):                # noqa: F811
    """他把说过的一条补上「别告诉别人」：那处改动里引着以前的字，出自这一条，不能发。"""
    c = lh.client()
    told_it(lh, env, c, uid(), LINE)
    with env.pool.connection() as conn:
        [r] = corrections.heads(conn)
        assert (r["payload"]["before"], r["payload"]["after"]) == (PLAIN, LINE)
        assert consent.carried(conn, {0: consent.corrected(conn, r["payload"], erase.ledger_top(conn))})[0] is None


# ───────────── 本机答的一轮 ─────────────

@pytest.mark.parametrize("question, answer, quiet", [("明天天气怎么样", "晴天。", False), ("告诉我现在几点", "三点。", False), ("折叠梯在哪儿", "借出去了。", True),
                                                      ("那样东西在哪儿", "在邻居那儿。", True)])
def test_the_banner_of_a_local_answer(lh, env, question, answer, quiet):  # noqa: F811
    """本机答的时候每一条都看得到。他问的、它答的提到了那一条，横幅只写「有一件事要跟你说」；没提到的照写。"""
    c = lh.client()
    lh.app.cloud = None
    for x in HUSHED:
        c.remember("habit", x)
        c.remember("fact", x)
    seen_all(lh, env)
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": answer}
    follow(c.send(conv := uid(), uid(), question))
    assert LINE in lh.local.asked(LOCAL_ANSWER)[-1]
    with env.pool.connection() as conn:
        assert consent.banner(conn, f"{conv}/1", answer) == (consent.QUIET if quiet else answer)


def test_a_local_answer_he_then_said_to_keep_in(lh, env):                # noqa: F811
    """本机照一条能发的答了；后来他给那一条补上「别告诉别人」：横幅从这时起不写。补在别的一条上的，不碍事。"""
    c = lh.client()
    lh.app.cloud = None
    e, other = c.remember("fact", PLAIN), c.remember("fact", "大提琴的弦断了")
    seen_all(lh, env)
    lh.local.answers[LOCAL_ANSWER] = {"points": [], "open": [], "answer": "折叠梯在邻居那儿。"}
    follow(c.send(conv := uid(), uid(), "折叠梯在哪儿"))
    assert set(head(env, conv, 1)["memory"]["read"]) == {e["id"], other["id"]}

    def banner() -> str:
        with env.pool.connection() as conn:
            return consent.banner(conn, f"{conv}/1", "折叠梯在邻居那儿。")
    c.rewrite(other["id"], "大提琴的弦断了，别告诉别人", "大提琴的弦断了")
    assert banner() == "折叠梯在邻居那儿。"
    c.rewrite(e["id"], LINE, PLAIN)
    assert banner() == consent.QUIET


# ───────────── 总账里说没说过 ─────────────

def test_a_line_he_took_away_still_counts(lh, env):                      # noqa: F811
    """写着别往外说的一条，他改掉了那几个字、去掉了：总账里照着它写的还在，./do 问 Gemini 以前照旧先问他。"""
    c = lh.client()
    e = c.remember("fact", LINE)
    c.rewrite(e["id"], PLAIN, LINE)
    c.rewrite(e["id"], None, PLAIN)
    lh.app.fill_memory()
    with env.pool.connection() as conn:
        assert consent.ever(conn, "2026-12-24-090000") == "记住的事"
