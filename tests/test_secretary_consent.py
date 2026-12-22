"""他本人的私事发不发云端（secretary/consent.py，docs/秘书后台.md「他本人的私事」）：没定规矩的类先只在本机答，答完来一张卡片；
这次发 / 这类以后都发 / 这类不发。真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务。话全是编的。"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_secretary import LOCAL_ANSWER, SENSITIVE, Lh, uid
from test_secretary_learn import learns
from test_secretary_proactive import proactive

from local_helper import erase
from local_helper.secretary import INBOX, ledger
from local_helper.secretary.client import ApiError, follow

WORDS = {"降压药": ("降压药", "健康"), "工资": ("工资", "钱"), "签证": ("签证", "身份和居留")}


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.local.answers[SENSITIVE] = mine
    yield h
    h.stop()


def mine(prompt: str) -> dict:
    """假模型认私事：全文里有 WORDS 里的词，就是他本人的那一类。"""
    text = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
    return {"items": [{"what": what, "topic": topic, "whose": "他本人"} for w, (what, topic) in WORDS.items() if w in text]}


def chat(lh, c, conv: str, text: str, cloud: list[str] | None = None) -> dict:
    """说一句（问题原样发出去）；cloud：这一轮云端给的回答（None：这一轮不该到云端）。"""
    lh.local.prepare = {"materials": [], "question": text, "entities": []}
    if cloud is not None:
        lh.cloud.answers.append(cloud)
    calls = lh.cloud.calls
    got = follow(c.send(conv, uid(), text))
    assert got["end"]["type"] == "done", got["end"]
    assert lh.cloud.calls == calls + (cloud is not None)
    return got


def head(env, conv: str, turn: int) -> dict:
    with env.pool.connection() as conn:
        return ledger.turn_head(conn, conv, turn)["payload"]


def decided(env) -> list[dict]:
    return [d for d in env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.decision'"
                                  " AND erased_by IS NULL") if d["point"] in ("cloud", "remember")]


def habits(lh) -> str:
    return Path(lh.settings.habits).read_text()


def test_answered_here_first_then_once(lh, env):
    """没定规矩：这一轮只在本机答，云端没碰；答完来一张卡片（不推送），“为什么”和“答的过程”里写着认出了什么。
    点“这次发”：照原样发给云端重答，这一轮的回答换成云端的，不记规矩。后面几轮只看这一轮的问题和资料：没说到的不问，
    又说到同一类还问。"""
    c = lh.client()
    c.push_token("ab" * 32)
    conv = uid()
    got = chat(lh, c, conv, "我的降压药还剩几天")
    assert got["end"]["message"]["text"] == "本机答的" and got["end"]["turn"]["answered_by"] == "local"
    assert [e["stage"] for e in got["events"] if e["type"] == "stage"][-1] == "local"
    p = head(env, conv, 1)
    assert (p["answered_by"], p["cloud_called"], "outgoing" in p) == ("local", False, False)
    assert "我的降压药还剩几天" in p["held"]["messages"][-1]["content"]
    assert p["sensitive"]["found"] == ["health"] and p["sensitive"]["ask"] == ["health"]
    (m,) = lh.wait(lambda: proactive(env, "cloud"))
    assert m["text"] == "这个问题要把你的〈健康〉信息发给云端的大模型（名字换成代号），它答得更好。发吗？"
    assert m["conversation_id"] == conv and lh.apns.got == []
    (ln,) = learns(env)
    assert (ln["point"], ln["topics"], ln["status"], ln["turn"], ln["message_id"]) == ("cloud", ["health"], "asked", 1, m["message_id"])
    items = c.sync("0")["items"]
    (learn,) = [i["learn"] for i in items if i["type"] == "learn"]
    assert (learn["about"], learn["status"], learn["line"]) == ("cloud", "asked", "健康")
    (why,) = c.decisions(message_id=m["message_id"])["decisions"]
    assert (why["chose"], why["basis"]) == ("这一轮只在本机答，先问你〈健康〉发不发", "self")
    assert why["why"] == "认出这一轮要发的有你的〈健康〉（降压药）；你还没定〈健康〉发不发给云端：拿不准的先不发"
    explain = {s["title"]: s["lines"] for s in c.turn(conv, 1)["explain"]}
    assert explain["发不发云端"] == ["这一轮的问题和资料里认出了你的〈健康〉（降压药）", "你还没定〈健康〉发不发给云端：这一轮先只在本机答，答完问你"]
    with pytest.raises(ApiError) as err:
        c.learn(ln["learn_id"], answer="yes")
    assert err.value.status == 400
    lh.cloud.answers.append(["吃到", "下周三。"])
    got = c.learn(ln["learn_id"], answer="once")
    assert (got["status"], got["habit_id"]) == ("once", None)
    lh.wait(lambda: head(env, conv, 1)["answered_by"] == "cloud")
    p = head(env, conv, 1)
    assert (p["answer"], p["local_answer"], p["resent"]["by"], p["cloud_called"]) == ("吃到下周三。", "本机答的", "once", True)
    assert lh.cloud.bodies[-1]["messages"] == p["outgoing"]["messages"]
    msgs = [i["message"] for i in c.sync("0")["items"] if i["type"] == "message" and i["message"]["id"] == f"{conv}/1"]
    assert (msgs[0]["text"], msgs[-1]["text"]) == ("本机答的", "吃到下周三。")              # 同步里那一轮的回答换成云端的（同一个编号）
    explain = {s["title"]: s["lines"] for s in c.turn(conv, 1)["explain"]}
    assert explain["发不发云端"][-1] == "你点了“这次发”：发给云端重答了，现在的回答是云端的"
    assert [d["chose"] for d in decided(env)] == ["这一轮只在本机答，先问你〈健康〉发不发", "这一轮发给云端重答（名字换成代号）"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.habit'") == 0
    assert c.learn(ln["learn_id"], answer="once")["status"] == "once"                  # 再点一样的：原样，不再发
    with pytest.raises(ApiError) as err:
        c.learn(ln["learn_id"], answer="never")
    assert err.value.status == 409
    assert lh.cloud.calls == 1
    chat(lh, c, conv, "那家药店几点关门", cloud=["九点。"])                              # 发过的那一轮进了前几轮：只看这一轮的，不问
    assert head(env, conv, 2)["sensitive"]["found"] == [] and "降压药" in str(lh.cloud.bodies[-1]["messages"][1])
    chat(lh, c, conv, "降压药饭前吃还是饭后吃")                                         # 这一轮又说到了，没记规矩：还问
    lh.wait(lambda: len(proactive(env, "cloud")) == 2)


def test_always_and_never_become_rules(lh, env):
    """“这类以后都发”：记一条习惯，再发这一轮；以后这类直接发云端，不再问。“这类不发”：记一条习惯，本机的回答留着；
    以后这类只在本机答，也不再问。两样都写决定记录。他在我的习惯.md 里改了，下一轮照改后的办。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "我这个月工资到了没")
    chat(lh, c, conv, "我的签证还有几天到期")
    by = {x["topics"][0]: x for x in lh.wait(lambda: len(learns(env)) == 2 and learns(env))}
    lh.cloud.answers.append(["你的签证", "还有 20 天。"])
    got = c.learn(by["status"]["learn_id"], answer="always")
    assert (got["status"], got["line"]) == ("always", "身份和居留的事可以发给云端（换代号）")
    lh.wait(lambda: head(env, conv, 2)["answered_by"] == "cloud")
    got = c.learn(by["money"]["learn_id"], answer="never")
    assert (got["status"], got["line"]) == ("never", "钱的事不发给云端，只在本机答")
    assert head(env, conv, 1)["answered_by"] == "local" and lh.cloud.calls == 1
    assert "- 身份和居留的事可以发给云端（换代号） ^h1" in habits(lh) and "- 钱的事不发给云端，只在本机答 ^h2" in habits(lh)
    assert [(d["point"], d["basis"], d["chose"]) for d in decided(env)][2:] == [
        ("remember", "said", "记下了（你的习惯）：身份和居留的事可以发给云端（换代号）"),
        ("cloud", "said", "这一轮发给云端重答（名字换成代号）"),
        ("remember", "said", "记下了（你的习惯）：钱的事不发给云端，只在本机答")]
    chat(lh, c, conv, "签证续签要带什么", cloud=["带护照。"])                             # 照规矩发，不问
    chat(lh, c, conv, "工资条上的税对吗")                                                 # 照规矩只在本机答，不问
    d3, d4 = lh.wait(lambda: decided(env)[-1]["turn"] == 4 and decided(env)[-2:])
    assert len(proactive(env, "cloud")) == 2
    assert (d3["chose"], d3["basis"], d3["turn"]) == ("发给云端（名字换成代号）", "habit", 3)
    assert {"kind": "chat.habit", "id": "h1"} in d3["refs"]
    assert d3["why"] == "认出这一轮要发的有你的〈身份和居留〉（签证）；按你的习惯「身份和居留的事可以发给云端（换代号）」"
    assert (d4["chose"], d4["basis"], d4["turn"]) == ("只在本机答，没发给云端", "habit", 4)
    explain = {s["title"]: s["lines"] for s in c.turn(conv, 4)["explain"]}
    assert explain["发不发云端"] == [                                                      # 只看这一轮的：前几轮的签证不算
        "这一轮的问题和资料里认出了你的〈钱〉（工资）", "钱：按你的习惯「钱的事不发给云端，只在本机答」不发", "只在本机答，没发给云端"]
    assert "钱的事" not in lh.local.asked(LOCAL_ANSWER)[-1]                              # 规矩不进本机回答的提示词
    sent = str(lh.cloud.bodies[-1])
    assert "身份和居留的事" not in sent                                                    # 也不发给云端
    Path(lh.settings.habits).write_text(habits(lh).replace("钱的事不发给云端，只在本机答", "钱的事可以发给云端（换代号）"))
    chat(lh, c, conv, "我的工资够不够付房租", cloud=["够。"])
    d5 = lh.wait(lambda: decided(env)[-1]["turn"] == 5 and decided(env)[-1])
    assert (d5["chose"], d5["why"]) == ("发给云端（名字换成代号）", "认出这一轮要发的有你的〈钱〉（工资）；按你的习惯「钱的事可以发给云端（换代号）」")
    assert "工资条上的税对吗" not in str(lh.cloud.bodies[-1])                               # 只在本机答的那一轮不在发出去的前几轮里


def test_two_topics_one_card_and_a_rule_for_one(lh, env):
    """一轮认出两类：一张卡片问两类，“这类不发”两类各记一条。一类定了不发、另一类没定：只在本机答，不问（问了也发不了）。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "降压药和工资哪个先算")
    (ln,) = lh.wait(lambda: learns(env))
    assert ln["topics"] == ["health", "money"]
    assert proactive(env, "cloud")[0]["text"].startswith("这个问题要把你的〈健康〉〈钱〉信息")
    got = c.learn(ln["learn_id"], answer="never")
    assert got["line"] == "健康的事不发给云端，只在本机答；钱的事不发给云端，只在本机答"
    chat(lh, c, conv, "降压药和签证")
    d = lh.wait(lambda: decided(env)[-1]["turn"] == 2 and decided(env)[-1])
    assert (d["chose"], d["basis"]) == ("只在本机答，没发给云端", "habit")
    assert head(env, conv, 2)["sensitive"]["ask"] == [] and len(learns(env)) == 1


def test_nothing_found_goes_to_the_cloud_and_writes_nothing(lh, env):
    """没认出私事：照常发云端，不写决定记录，不问。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "明天天气怎么样", cloud=["晴。"])
    assert head(env, conv, 1)["sensitive"]["found"] == []
    chat(lh, c, conv, "降压药还剩几天")
    (m,) = lh.wait(lambda: proactive(env, "cloud"))
    assert [d["turn"] for d in decided(env)] == [2] and [x["turn"] for x in learns(env)] == [2]


def test_erase_takes_the_card_and_keeps_the_rule(lh, env):
    """删对话：卡片、问的那一次、决定记录、留着没发的全文一起删；他定的规矩（我的习惯里那一行）留着。"""
    c = lh.client()
    conv = uid()
    chat(lh, c, conv, "降压药还剩几天")
    (ln,) = lh.wait(lambda: learns(env))
    c.learn(ln["learn_id"], answer="never")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    assert learns(env) == [] and decided(env) == []
    for kind in ("chat.proactive", "gateway.turn"):
        assert env.scalar("SELECT count(*) FROM records WHERE kind = %s AND erased_by IS NULL", kind) == 0
    assert "健康的事不发给云端，只在本机答" in habits(lh)
    with pytest.raises(ApiError) as err:
        c.learn(ln["learn_id"], answer="never")
    assert err.value.status == 410


def test_erasing_the_memo_wipes_what_was_private_about_its_reminder(lh, env):
    """本机备注里写着「吃降压药」、只在本机答的一轮：建这条提醒的口述备忘删了（不带 --turns），“发不发云端”那条决定、要发的全文里
    都没有这几个字；之后点“这次发”，发出去的也没有。"""
    from test_secretary_erase import heard, holding, run, the_memo
    from test_secretary_learn import retimed
    from test_secretary import CORRECT
    c = lh.client()
    _, t = heard(lh, c, "吃降压药")
    lh.local.correct = True
    lh.local.answers[CORRECT] = {"changes": [{**retimed("r1", "后天下午四点"), "what": None, "reason": None}]}
    chat(lh, c, INBOX, "那条提醒改到后天下午四点")
    lh.local.correct = False
    (ln,) = lh.wait(lambda: learns(env))
    assert "（降压药）" in decided(env)[0]["why"] and "吃降压药" in head(env, INBOX, 1)["held"]["messages"][-1]["content"]
    run(env, lh, the_memo(t))
    assert holding(env, "降压药") == {}
    assert decided(env)[0]["why"].startswith("认出这一轮要发的有你的〈健康〉（已删）；")
    lh.cloud.answers.append(["好的。"])
    c.learn(ln["learn_id"], answer="once")
    lh.wait(lambda: head(env, INBOX, 1)["answered_by"] == "cloud")
    assert "降压药" not in str(lh.cloud.bodies[-1]) and "那条提醒改到后天下午四点" in str(lh.cloud.bodies[-1])
