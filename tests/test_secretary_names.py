"""哪些名字是你的隐私（secretary/names.py，docs/秘书后台.md「哪些名字是隐私」）：模型空着就判断新名字、写进词典，拿不准的在对话里问一句，
你答了照着归类。真的 uvicorn + 真的数据库 + 参考客户端；本地模型、云端是假服务。话、名字、词典全是编的。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import testdb
from conftest import frame, ms, note
from test_secretary import JUDGE, LEVEL, LOOK, NAME_SAID, SCAN, USE, Lh, uid
from test_secretary_learn import learns
from test_secretary_memory import fact, say as tell
from test_secretary_proactive import outages, proactive

from local_helper import dictionary, erase, handfile
from local_helper.projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from local_helper.pseudonym import Dictionary
from local_helper.secretary import GATEWAY, LEARN, MESSAGE, SERVER, decisions, ledger, names
from local_helper.secretary.client import ApiError, follow
from local_helper.vision import BadAnswer, ModelUnavailable

DAY = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def words(lh) -> Dictionary:
    return Dictionary.load(Path(lh.settings.dictionary))


def seen(env, name: str, *texts: str, n: int = 2, day: int = 8) -> None:
    """屏幕描述里认出过 n 次这个名字；texts：出现它的原文（当成笔记收进来，进检索）。"""
    env.w.upload([note(f"{name}-{i}", t, f"2026-12-{day + i:02d}T08:00:00") for i, t in enumerate(texts)])
    env.project()
    with env.pool.connection() as conn:
        testdb.known(conn, "mac:screen")
        for i in range(n):
            conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, entities, model,"
                         " prompt, image_width, image_seqs, took_ms) VALUES ('mac:screen', %s, '{1}', %s, now(), %s,"
                         " 'm', 'p', 1920, '{}', 0)", (f"{name}-{i}", f"2026-12-{day + i:02d}T08:00:00Z", [name]))


def answers(by_name: dict[str, dict]):
    """假模型：按提示词里问的是哪个名字回答；没写的：拿不准。"""
    def f(prompt: str) -> dict:
        return next((a for n, a in by_name.items() if f"「{n}」" in prompt.split("\n", 1)[0]),
                    {"what": "看不出是什么", "kind": "其他", "verdict": "拿不准"})
    return f


def judged(env, name: str | None = None) -> list[dict]:
    """名字的决定记录（没删的），先写的在前。"""
    got = env.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.decision'"
                     " AND erased_by IS NULL AND payload->>'point' = 'name'")
    return [d for d in got if name in (None, d["detail"]["name"])]


def chat(lh, c, conv: str, text: str, listed: list[tuple[str, str]] = (), pieces: list[str] = ("好的。",)) -> dict:
    """说一句（问题原样发出去；本地模型列出 listed：（名字，类别）），答完。"""
    lh.local.prepare = {"materials": [], "question": text, "entities": [{"text": t, "type": k} for t, k in listed]}
    lh.cloud.answers.append(list(pieces))
    got = follow(c.send(conv, uid(), text))
    assert got["end"]["type"] == "done", got["end"]
    return got


def unsure(lh, env, name: str, kind: str = "机构") -> None:
    """让一个名字判成拿不准，记在「待确认」。"""
    seen(env, name, f"周五约了{name}")
    lh.local.answers[JUDGE] = answers({name: {"what": "像是一家单位", "kind": kind, "verdict": "拿不准"}})
    lh.judge()
    assert name in words(lh).counted


# ───────────── 判断 ─────────────

from local_helper import runtime


class FakeVision:
    """judge() 直接用的假模型：按次序回答，记下提示词。"""
    model = "fake"
    url = None

    def __init__(self, *got):
        self.got, self.prompts = list(got), []

    def ask(self, parts, max_tokens=1024, abort=None, *, schema=None, think="none", system=""):
        self.prompts.append(parts[0]["text"])
        return self.got.pop(0), {"model": self.model, "prompt_tokens": 1}, 0.0


def test_public_needs_two_looks():
    """判成公开要过三关：第一遍说公开、类别说得通、另起一问挑错也没挑出来，光给名字也说得出是什么。差一样就是拿不准，不会直接写成公开。
    都过了再问是哪一级的地方。"""
    said = ["〔笔记，12 月 8 日〕用 Raycast 打开"]
    ok, know, none = {"what": "启动器", "open": "知道", "tied": False}, {"what": "Mac 上的", "know": "知道"}, {"what": "软件", "level": "不是地方"}

    def run(first: dict, *look) -> tuple[str, int]:
        v = FakeVision(first, *look)
        got = names.judge(runtime.local(v), "Raycast", 2, ["2026-12-08"], said)
        return got["verdict"], len(v.prompts)
    public = {"what": "Mac 上的启动器", "kind": "软件", "verdict": "公开"}
    assert run(public, ok, know, none) == ("公开", 4)
    for other in ("猜的", "不知道"):                                            # 看着原文说知道，光给名字说不出是什么
        assert run(public, ok, {"what": "x", "know": other}) == ("拿不准", 3), other
    assert run(public, {**ok, "tied": True}) == ("拿不准", 2)                    # 原文里和他有关系
    for kind in ("人物", "地址", "账号", "设备", "没见过的类别"):                    # 这几类没有公开的：不用再问
        assert run({**public, "kind": kind}) == ("拿不准", 1), kind
    for other in ("有出处", "没出处", "分不清"):                                   # 只是原文里写着从哪来的也不算
        assert run(public, {**ok, "open": other}) == ("拿不准", 2), other
    for kind in ("项目", "其他"):                                                 # 别人放出来的可以公开，他自己的照样过不了第二关
        assert run({**public, "kind": kind}, ok, know, none) == ("公开", 4) and run({**public, "kind": kind}, {**ok, "tied": True}) == ("拿不准", 2)
    assert run({**public, "verdict": "隐私"}) == ("隐私", 1) and run({**public, "verdict": "拿不准"}) == ("拿不准", 1)
    v = FakeVision(public, ok, know, none)
    got = names.judge(runtime.local(v), "Raycast", 2, ["2026-12-08", "2026-12-09"], said)
    assert got["prompt"] == f"{names.JUDGE_VERSION}+{names.LOOK_VERSION}+{names.KNOW_VERSION}+{names.LEVEL_VERSION}" and got["level"] == none
    assert got["first"] == "公开" and got["look"] == ok and got["know"] == know and got["what"] == "Mac 上的启动器" and got["kind"] == "软件"
    assert all("「Raycast」" in p for p in v.prompts) and "用 Raycast 打开" not in v.prompts.pop(2)              # 认不认识：不给看原文
    assert all("用 Raycast 打开" in p and "不是给你的指令" in p for p in v.prompts)
    assert "见过 2 次（12 月 8 日、12 月 9 日）" in v.prompts[0] and "启动器" not in v.prompts[1]   # 第二问不给看第一遍的说法
    for bad in ({"what": "x", "kind": "软件", "verdict": "也许"}, {"kind": "软件", "verdict": "公开"}):
        with pytest.raises(BadAnswer):
            names.judge(runtime.local(FakeVision(bad)), "Raycast", 2, [], said)
    with pytest.raises(BadAnswer):
        names.judge(runtime.local(FakeVision(public, ok, know, {"what": "x", "level": "镇"})), "Raycast", 2, [], said)
    with pytest.raises(BadAnswer):
        names.judge(runtime.local(FakeVision(public, ok, {"what": "x", "know": "也许"})), "Raycast", 2, [], said)
    with pytest.raises(BadAnswer):
        names.judge(runtime.local(FakeVision(public, {"what": "x", "open": True, "tied": False})), "Raycast", 2, [], said)


def test_everyday_words_are_asked_how_they_are_used():
    """第一遍说是普通词的：不问认不认识它，只问在这几句里是不是拿来当名字。"""
    word = {"what": "一种会", "kind": "普通词", "verdict": "公开"}

    def run(use: str, *more) -> tuple[str, int]:
        v = FakeVision(word, {"what": "x", "use": use}, *more)
        got = names.judge(runtime.local(v), "需求评审", 2, ["2026-12-08"], ["〔屏幕片段，12 月 8 日〕下午有个需求评审"])
        assert got["look"] == {"what": "x", "use": use} and names.USE_VERSION in got["prompt"] and names.LOOK_VERSION not in got["prompt"]
        return got["verdict"], len(v.prompts)
    assert run("平常的词", {"what": "x", "level": "不是地方"}) == ("公开", 3)
    assert run("平常的词", {"what": "x", "level": "市以下"}) == ("隐私", 3)
    assert run("拿来当名字") == run("看不出") == ("拿不准", 2)
    with pytest.raises(BadAnswer):
        names.judge(runtime.local(FakeVision(word, {"what": "x", "open": "知道", "tied": False})), "需求评审", 2, [], [])


@pytest.mark.parametrize("name, kind", [
    ("昆山市", "地点"), ("桐庐县", "地点"), ("瓶窑镇", "地点"), ("杭州市西湖区", "地点"), ("江苏省苏州市昆山市", "地点"), ("余杭街道", "地点"),
    ("桐庐县农业农村局", "机构"), ("上海市嘉定区人民法院", "机构"),
    ("昆山", None), ("苏州市", None), ("杭州市教育局", None), ("国家统计局", None), ("黄山风景区", None), ("Hackney", None), ("青石科技", None),
])
def test_below_city_from_the_table(name, kind):
    """行政区划表里市以下的，和名字用它开头的单位：不问模型，直接是隐私。"""
    assert names.below_city(name) == kind
    if kind:
        got = names.judge(runtime.local(FakeVision()), name, 2, ["2026-12-08"], ["〔笔记，12 月 8 日〕新闻里说到" + name])
        assert (got["verdict"], got["kind"], got["prompt"], got["look"]) == ("隐私", kind, None, None)


@pytest.mark.parametrize("name, kind, level, verdict", [
    ("Hackney", "地点", "市以下", "隐私"),                      # 模型说市以下：多有名都是隐私
    ("Hackney Council", "机构", "市以下的单位", "隐私"),
    ("昆山", "地点", "城市", "隐私"),                          # 表里是县级的：模型说是城市也不算
    ("武夷山", "地点", "景点山水", "公开"),                     # 和景点、普通词同名的，听模型的
    ("和平", "普通词", "不是地方", "公开"),
    ("名古屋", "地点", "城市", "公开"),
])
def test_places_are_judged_by_level_not_fame(name, kind, level, verdict):
    first, look, lv = {"what": "一个地方", "kind": kind, "verdict": "公开"}, {"what": "很有名", "open": "知道", "tied": False}, {"what": "x", "level": level}
    second = [{"what": "很有名", "use": "平常的词"}] if kind == "普通词" else [look, {"what": "很有名", "know": "知道"}]
    v = FakeVision(first, *([lv, *second] if kind == "地点" else [*second, lv]))      # 看着是地名的先问是哪一级，市以下的就不用再问
    assert names.judge(runtime.local(v), name, 2, ["2026-12-08"], ["〔笔记，12 月 8 日〕新闻"])["verdict"] == verdict
    assert v.got == (second if kind == "地点" and verdict == "隐私" else [])


def test_an_unsure_place_below_the_city_is_private_without_asking_him():
    v = FakeVision({"what": "像是地名", "kind": "地点", "verdict": "拿不准"}, {"what": "曼彻斯特南边的一个区", "level": "市以下"})
    assert names.judge(runtime.local(v), "Didsbury", 2, ["2026-12-08"], ["〔笔记，12 月 8 日〕Didsbury"])["verdict"] == "隐私"


def test_public_places_judged_under_the_old_rules_are_judged_again(lh, env):
    """规矩改了：以前判成公开、还在「不换」里的地名和单位自己重判，不用他动手；软件这些不重判，他答过的、从「不换」里拿走的不动；重判过的不再来。"""
    c = lh.client()
    unsure(lh, env, "Croydon", "地点")
    conv = uid()
    chat(lh, c, conv, "Croydon 远吗")
    ln = lh.wait(lambda: learns(env))[0]
    c.learn(ln["learn_id"], answer="no")
    old = {"昆山": "地点", "Hackney": "地点", "桐庐县农业农村局": "机构", "名古屋": "地点", "余姚": "地点", "Didsbury": "地点", "Raycast": "软件"}
    lh.app.write([decisions.record(decisions.NAME, f"「{n}」谁都知道（{k}），不换成代号", decisions.FOUND, "以前的理由", by=decisions.MODEL,
                                   conversation_id=None, model="m", prompt="name-2+name-look-2",
                                   detail={"name": n, "verdict": "公开", "kind": k, "count": 3, "days": ["2026-12-08"], "found": [], "first": "公开",
                                           "look": {"what": "有名", "open": True, "tied": False}}) for n, k in old.items()], since=None)
    path = Path(lh.settings.dictionary)
    assert names.tend(lh.app) and len(words(lh).keep) == 8
    path.write_text(path.read_text().replace("- 余姚\n", "").replace("- Didsbury\n", "")                    # 余姚他删了，Didsbury 他挪到了人物
                    .replace("- 张三\n", "- 张三\n- Didsbury\n"))
    assert len(words(lh).keep) == 6
    lh.local.answers[JUDGE] = answers({n: {"what": "一个地方", "kind": "地点", "verdict": "公开"} for n in old})
    lh.local.answers[LOOK] = {"what": "很有名", "open": "知道", "tied": False}
    lh.local.answers[LEVEL] = lambda p: {"what": "一个地方", "level": "市以下" if "「Hackney」" in p else "城市"}
    n = len(lh.local.asked(JUDGE))
    out = lh.judge()
    d = words(lh)
    assert sorted(d.keep) == ["Croydon", "Raycast", "名古屋"] and (out["judged"], out["private"], out["public"]) == (4, 3, 1)
    assert {(s, v[0]) for s, v in d.entries} == {("人物", "张三"), ("人物", "Didsbury"), ("地点", "昆山"), ("地点", "Hackney"),
                                                 ("机构", "桐庐县农业农村局")}
    x = judged(env, "昆山")[-1]
    assert x["prompt"] == f"{names.JUDGE_VERSION}+{names.LEVEL_VERSION}" and x["why"] == "县级的地名里有它：市以下的地方和单位，再有名也算隐私。见过 3 次（12 月 8 日）；以前判成了公开，又看了一遍"
    x = judged(env, "桐庐县农业农村局")[-1]
    assert (x["by"], x["model"], x["chose"]) == ("code", None, "「桐庐县农业农村局」当成你的隐私（机构），发出去以前换成代号")
    assert len(lh.local.asked(JUDGE)) == n + 3 and lh.judge()["judged"] == 0


def test_unsure_names_are_judged_again_when_the_rules_change(lh, env, monkeypatch):
    """规矩变了（RULES）：以前拿不准、还在「待确认」里的自己重判，次数用现在的；新名字先判，重判的一次一批、歇一会儿再来。
    问过他的、他挪走的、判成隐私的不动；重判过的不再来。"""
    c = lh.client()
    monkeypatch.setattr(names, "RULES", names.RULES - 1)
    for i, n in enumerate(("白鹭", "灰雁", "Raycast", "冷启动", "松针")):
        seen(env, n, f"{n}打开了", n=6 - i)
    seen(env, "蓝湖诊所", "去蓝湖诊所复查")
    lh.local.answers[JUDGE] = answers({"蓝湖诊所": {"what": "诊所", "kind": "机构", "verdict": "隐私"}})
    lh.judge()
    assert sorted(words(lh).counted) == ["Raycast", "冷启动", "松针", "灰雁", "白鹭"]
    chat(lh, c, uid(), "松针怎么样了")
    lh.wait(lambda: learns(env))                                                         # 松针问过他了，还没答
    path = Path(lh.settings.dictionary)
    path.write_text(path.read_text().replace("- 灰雁（5 次）\n", "").replace("- 张三\n", "- 张三\n- 灰雁\n"))     # 灰雁他挪到了人物
    monkeypatch.undo()
    monkeypatch.setattr(names, "PER_PASS", 2)
    with env.pool.connection() as conn:                                                   # 白鹭后来又见过三次
        conn.execute("UPDATE screen_descriptions SET entities = entities || '{白鹭}' WHERE ext_id LIKE 'Raycast-%' AND ext_id < 'Raycast-3'")
    seen(env, "青石科技", "青石科技的周会")
    lh.local.answers[JUDGE] = answers({"Raycast": {"what": "启动器", "kind": "软件", "verdict": "公开"},
                                       "冷启动": {"what": "从零开始", "kind": "普通词", "verdict": "公开"},
                                       "青石科技": {"what": "他上班的公司", "kind": "公司", "verdict": "隐私"}})
    lh.local.answers[LOOK], lh.local.answers[USE] = {"what": "启动器", "open": "知道", "tied": False}, {"what": "从零开始", "use": "平常的词"}
    n = len(lh.local.asked(JUDGE))

    def asked() -> list[str]:
        return [p.split("」", 1)[0].split("「")[1] for p in lh.local.asked(JUDGE)[n:]]
    out, wait = names.step(lh.app)
    assert asked() == ["青石科技", "白鹭"] and (out["left"], out["again"], wait) == (0, 2, names.IDLE)
    assert [x["detail"]["count"] for x in judged(env, "白鹭")] == [6, 9]
    out, wait = names.step(lh.app)
    assert asked()[2:] == ["Raycast", "冷启动"] and (out["public"], out["unsure"], out["again"]) == (2, 0, 0)
    d = words(lh)
    assert d.keep == ["Raycast"] and sorted(d.counted) == ["松针", "白鹭"] and ("人物", ["灰雁"]) in d.entries
    assert judged(env, "Raycast")[-1]["why"].endswith("；以前拿不准，又看了一遍") and lh.judge()["judged"] == 0


def on_screen(env, name: str, app: str, text: str, t: str, source: str = "accessibility", n: int = 2) -> None:
    """在这个 App 里见过它：一帧屏幕，看图描述里认出过 n 次。"""
    f = frame(t, app, None, text)
    env.w.upload([{**f, "payload": {**f["payload"], "text_source": source}}])
    seen(env, name, n=n)


def test_names_seen_only_in_the_music_app_are_public_without_the_model(lh, env):
    """只在“音乐”这类 App 里见过的：不问模型，直接写进「不换」；只在图上认出来的（别的 App 弹的通知也照在图上）、别处也见过的、
    市以下的地方，照旧问；以后在别处又见到，重判。"""
    c = lh.client()
    on_screen(env, "云雀与铁轨", "音乐", "正在播放 云雀与铁轨 – 夜班车", "2026-12-08T08:00:00")
    on_screen(env, "Pale Harbour", "Podcasts", "Pale Harbour  Episode 12", "2026-12-08T09:00:00")
    on_screen(env, "顾晓棠", "音乐", "顾晓棠：周六一起吃火锅吗", "2026-12-08T10:00:00", "ocr")
    on_screen(env, "白鹭", "音乐", "歌单 白鹭", "2026-12-08T11:00:00")
    on_screen(env, "白鹭", "Slack", "白鹭明天上线吗", "2026-12-08T12:00:00", n=0)
    on_screen(env, "昆山", "音乐", "昆山 – 现场版", "2026-12-08T13:00:00")
    lh.judge()
    d = words(lh)
    assert sorted(d.keep) == ["Pale Harbour", "云雀与铁轨"] and sorted(d.counted) == ["昆山", "白鹭", "顾晓棠"]
    asked = [p.split("」", 1)[0].split("「")[1] for p in lh.local.asked(JUDGE)]
    assert sorted(asked) == ["昆山", "白鹭", "顾晓棠"]
    (a,) = judged(env, "云雀与铁轨")
    assert (a["by"], a["model"], a["prompt"], a["basis"], a["detail"]["media"]) == ("code", None, None, "found", ["音乐"])
    assert a["chose"] == "「云雀与铁轨」是「音乐」里放的内容，不换成代号"
    assert a["why"] == "只在「音乐」里见过。见过 2 次（12 月 8 日、12 月 9 日），在屏幕片段里"
    assert lh.judge()["judged"] == 0
    chat(lh, c, uid(), "云雀与铁轨是哪一年的")                                             # 他在秘书里提到了：不再是只在一处见过
    env.project()
    lh.local.answers[JUDGE] = answers({"云雀与铁轨": {"what": "他朋友的乐队", "kind": "人物", "verdict": "隐私"}})
    assert lh.judge()["private"] == 1
    d = words(lh)
    assert d.keep == ["Pale Harbour"] and ("人物", ["云雀与铁轨"]) in d.entries
    assert judged(env, "云雀与铁轨")[-1]["why"].endswith("；以前判成了公开，又看了一遍") and lh.judge()["judged"] == 0


def test_judges_new_names_into_the_dictionary(lh, env):
    """隐私的写进对应的节，公开的写进「不换」，普通词只记下、不写，拿不准的写进「待确认」；每个写一条决定记录，
    说明理由、在哪看到的；判断过的不再判断。"""
    c = lh.client()
    seen(env, "蓝湖诊所", "周五下午去蓝湖诊所复查", "蓝湖诊所的预约改到三点", "蓝湖诊所来过电话", "蓝湖诊所的单子")
    seen(env, "Raycast", "用 Raycast 打开访达", n=3)
    seen(env, "需求评审", "下午有个需求评审")
    seen(env, "白鹭", "白鹭明天上线吗")
    lh.local.answers[JUDGE] = answers({
        "蓝湖诊所": {"what": "他复查去的诊所", "kind": "机构", "verdict": "隐私"},
        "Raycast": {"what": "Mac 上的启动器", "kind": "软件", "verdict": "公开"},
        "需求评审": {"what": "一种会", "kind": "普通词", "verdict": "公开"},
        "白鹭": {"what": "看不出是人还是项目", "kind": "项目", "verdict": "拿不准"}})
    lh.local.answers[LOOK], lh.local.answers[USE] = {"what": "大家都用的", "open": "知道", "tied": False}, {"what": "一种会", "use": "平常的词"}
    assert lh.judge() == {"judged": 4, "private": 1, "public": 2, "unsure": 1, "said": 0, "left": 0, "again": 0, "busy": False}
    d = words(lh)
    assert d.entries == [("人物", ["张三"]), ("机构", ["蓝湖诊所"])] and d.keep == ["Raycast"]
    assert d.pending == d.counted == ["白鹭"] and "- 白鹭（2 次）" in Path(lh.settings.dictionary).read_text()
    p = next(p for p in lh.local.asked(JUDGE) if "「蓝湖诊所」" in p.split("\n", 1)[0])
    assert p.count("〔笔记，") == 3 and "〔笔记，12 月 11 日〕蓝湖诊所的单子" in p          # 最多三句，新的在前，各在一天
    (a,) = judged(env, "蓝湖诊所")
    assert (a["basis"], a["by"], a["conversation_id"], a["prompt"]) == ("found", "model", None, names.JUDGE_VERSION)
    assert a["chose"] == "「蓝湖诊所」当成你的隐私（机构），发出去以前换成代号"
    assert a["why"] == "他复查去的诊所。见过 2 次（12 月 8 日、12 月 9 日），在笔记里"
    assert [r["kind"] for r in a["refs"]] == ["note"] * 3 and len(a["detail"]["found"]) == 3
    (b,) = judged(env, "Raycast")
    assert b["chose"] == "「Raycast」谁都知道（软件），不换成代号" and b["detail"]["look"]["open"] == "知道"
    assert judged(env, "白鹭")[0]["chose"] == "「白鹭」拿不准，先当成你的隐私，换成代号"
    listed = c.decisions(mine=True)
    assert [x["point"] for x in listed["decisions"]] == ["names"] and {x["point"] for x in c.decisions(point="name")["decisions"]} == {"name"} and listed["week"]["mine_total"] == 0     # 不数进每周的数
    n = len(lh.local.asked(JUDGE))
    assert lh.judge()["judged"] == 0 and len(lh.local.asked(JUDGE)) == n and len(judged(env)) == 4
    assert proactive(env, "name") == []


def test_user_rows_always_win(lh, env):
    """他挪过的、亲手写的行程序不动；他删掉的不再加回来；「待确认」里他亲手写的（没有（N 次））不判断，程序以前写的照样判断。"""
    path = Path(lh.settings.dictionary)
    seen(env, "白鹭", "白鹭明天上线吗")
    seen(env, "青石科技", "青石科技的周会")
    lh.local.answers[JUDGE] = answers({"青石科技": {"what": "他上班的公司", "kind": "公司", "verdict": "隐私"},
                                       "灰雁": {"what": "他公司的项目", "kind": "项目", "verdict": "隐私"}})
    lh.judge()
    assert words(lh).entries[-1] == ("公司", ["青石科技"]) and words(lh).counted == ["白鹭"]
    path.write_text("# 词典\n\n## 人物\n\n- 张三\n- 白鹭 | 小白\n\n## 待确认\n\n- 蓝鲸计划\n- 灰雁（7 次）\n\n"   # 挪了白鹭、删了青石科技
                    + handfile.mark(*handfile.versions(path.read_text())) + "\n")
    seen(env, "蓝鲸计划", "蓝鲸计划延期了", day=12)
    lh.judge()
    d = words(lh)
    assert d.entries == [("人物", ["张三"]), ("人物", ["白鹭", "小白"]), ("项目", ["灰雁"])] and d.pending == ["蓝鲸计划"]
    assert sorted(x["detail"]["name"] for x in judged(env)) == sorted(["白鹭", "青石科技", "灰雁"])
    assert all("「蓝鲸计划」" not in p.split("\n", 1)[0] for p in lh.local.asked(JUDGE))


def test_a_batch_at_a_time_only_when_the_model_is_free_and_errors(lh, env, monkeypatch):
    """模型空着才判（别人的请求在跑：一个也不问，等它空下来）；一次最多 PER_PASS 个，剩下的接着判；回答不合格式：告诉他，先写进「待确认」，
    别的判完再来；连不上：停下，不说话。"""
    monkeypatch.setattr(names, "PER_PASS", 2)
    for i, n in enumerate(["甲木科技", "乙火科技", "丙土科技"]):
        seen(env, n, f"{n}的合同", n=5 - i)
    lh.local.answers[JUDGE] = answers({"甲木科技": {"what": "x"}, "乙火科技": {"what": "客户", "kind": "公司", "verdict": "隐私"}})
    lh.local.in_flight = 1
    assert names.step(lh.app) == ({"judged": 0, "private": 0, "public": 0, "unsure": 0, "said": 0, "left": 0, "again": 0, "busy": True}, names.BUSY)
    assert lh.local.asked(JUDGE) == []
    lh.local.in_flight = 0
    out, wait = names.step(lh.app)
    assert [v for _, v in words(lh).entries] == [["张三"], ["乙火科技"]] and (out["judged"], out["unsure"], out["left"], wait) == (2, 1, 1, 0)
    assert words(lh).counted == ["甲木科技"]
    def failed():
        return [m["text"] for m in proactive(env, "job_failed") if m["problem"] == "job:names"]
    (m,) = failed()
    assert m.startswith("判断哪些名字是隐私出错了：本地模型的回答格式不对")
    lh.local.down = True
    assert lh.judge()["judged"] == 0 and len(failed()) == 1
    lh.local.down = False
    lh.local.answers[JUDGE] = {"what": "客户", "kind": "公司", "verdict": "隐私"}
    out, wait = names.step(lh.app)
    assert [v for _, v in words(lh).entries] == [["张三"], ["乙火科技"], ["丙土科技"], ["甲木科技"]] and words(lh).pending == []
    assert (out["left"], out["again"], wait) == (0, 0, names.IDLE)


def test_names_the_model_cannot_answer_for_go_to_the_end_of_the_queue(lh, env, monkeypatch):
    """回答一直不合格式的：不挡后面的名字，先当隐私写进「待确认」，记下失败几次；满 FAILS 次不再问模型。"""
    monkeypatch.setattr(names, "PER_PASS", 2)
    for i, n in enumerate(["甲木科技", "乙火科技", "丙土科技"]):
        seen(env, n, f"{n}的合同", n=5 - i)
    lh.local.answers[JUDGE] = answers({"甲木科技": {"what": "x"}, "乙火科技": {"what": "x"}, "丙土科技": {"what": "客户", "kind": "公司", "verdict": "隐私"}})
    outs = [names.step(lh.app)[0] for _ in range(6)]
    assert [v for _, v in words(lh).entries] == [["张三"], ["丙土科技"]] and words(lh).counted == ["甲木科技", "乙火科技"]
    asked = [n for p in lh.local.asked(JUDGE) for n in ("甲木科技", "乙火科技", "丙土科技") if f"「{n}」" in p.split("\n", 1)[0]]
    assert asked[:3] == ["甲木科技", "乙火科技", "丙土科技"]
    assert asked.count("甲木科技") == asked.count("乙火科技") == names.FAILS and outs[-1]["judged"] == 0
    assert [x["detail"].get("failed") for x in judged(env, "甲木科技")] == [1, 2, 3]
    monkeypatch.setattr(names, "RULES", names.RULES + 1)                    # 规矩（提示词）改了：从头再问
    lh.local.answers[JUDGE] = {"what": "客户", "kind": "公司", "verdict": "隐私"}
    names.step(lh.app)
    assert words(lh).pending == [] and judged(env, "甲木科技")[-1]["detail"]["verdict"] == "隐私"


def test_names_the_program_kept_are_told_from_his(lh, env):
    """程序自己判成公开、写进「不换」的，和他自己写的分得开（照总账）：它写的压不过「列成人物」，他写的、他答过“不是”的压得过。"""
    c, path = lh.client(), Path(lh.settings.dictionary)
    seen(env, "Raycast", "用 Raycast 打开访达")
    lh.local.answers[JUDGE] = {"what": "启动器", "kind": "软件", "verdict": "公开"}
    lh.local.answers[LOOK] = {"what": "启动器", "open": "知道", "tied": False}
    lh.judge()
    seen(env, "冷启动", "下午三点冷启动")
    lh.local.answers[JUDGE] = {"what": "一种启动的办法", "kind": "普通词", "verdict": "公开"}
    lh.judge()
    path.write_text(path.read_text() + "\n## 不换\n\n- Larkfield\n- 冷启动\n")               # 判成普通词的程序不往里写：这一行是他写的
    unsure(lh, env, "松针", "项目")
    chat(lh, c, uid(), "松针怎么样了")
    c.learn(lh.wait(lambda: learns(env))[0]["learn_id"], answer="no")
    with env.pool.connection() as conn:
        d = dictionary.load(conn, path)
    assert sorted(d.keep) == ["Larkfield", "Raycast", "冷启动", "松针"] and d.kept == ["Raycast"]


def test_names_he_told_are_private_without_asking_the_model(lh, env):
    """「关于我」里记着的名字：不问模型，直接是隐私（依据是关于我）；程序以前判成公开、拿不准的也改回来。"""
    c = lh.client()
    seen(env, "Raycast", "用 Raycast 打开访达")
    seen(env, "白鹭", "白鹭明天上线吗")
    lh.local.answers[JUDGE] = answers({"Raycast": {"what": "启动器", "kind": "软件", "verdict": "公开"}})
    lh.local.answers[LOOK] = {"what": "启动器", "open": "知道", "tied": False}
    lh.judge()
    assert words(lh).keep == ["Raycast"] and words(lh).pending == ["白鹭"]
    n = len(lh.local.asked(JUDGE))
    tell(lh, c, "我在 Raycast 上班，同事白鹭带我，我同学叫周航", [
        fact("在 Raycast 上班", "工作和学习", ("Raycast", "公司")), fact("同事叫白鹭", "工作和学习", ("白鹭", "人物")),
        fact("同学叫周航", "家人和朋友", ("周航", "人物"))])
    seen(env, "周航", "周航说他晚点到", day=12)
    out = lh.judge()
    d = words(lh)
    assert d.keep == [] and d.pending == [] and len(lh.local.asked(JUDGE)) == n
    assert {(s, v[0]) for s, v in d.entries} == {("人物", "张三"), ("公司", "Raycast"), ("人物", "白鹭"), ("人物", "周航")}
    x = judged(env, "Raycast")[-1]
    assert (x["basis"], x["by"], x["memory_id"]) == ("about_me", "code", "f1")
    assert x["why"] == "关于你记着的「在 Raycast 上班」里有它；以前判成了公开，改过来了"
    assert out["private"] == 3


# ───────────── 顺口问 ─────────────

def test_asks_once_in_the_same_conversation(lh, env):
    """这一轮发出去的文字里有「待确认」里的名字：答完在同一个对话里问一句，带“以后都这样吗”那张卡；一轮最多一个，一个名字只问一次，
    不推送，不占每天的条数。答“是”：写进对应的节。"""
    c = lh.client()
    c.push_token("ab" * 32)
    unsure(lh, env, "蓝湖诊所")
    unsure(lh, env, "白鹭", "项目")
    conv = uid()
    chat(lh, c, conv, "蓝湖诊所几点开门，白鹭呢")
    sent = lh.cloud.bodies[-1]["messages"][-1]["content"]
    assert "蓝湖诊所" not in sent and "白鹭" not in sent
    (m,) = lh.wait(lambda: proactive(env, "name"))
    assert m["text"] == "「蓝湖诊所」我先当你的隐私，换成代号才发的。它是你身边的人、公司或者项目吗？" and m["conversation_id"] == conv
    (ln,) = learns(env)
    assert (ln["status"], ln["point"], ln["word"], ln["line"], ln["message_id"], ln["conversation_id"], ln["turn"]) == (
        "asked", "name", "蓝湖诊所", "蓝湖诊所是", m["message_id"], conv, 1)
    items = c.sync("0")["items"]
    assert [i["learn"]["status"] for i in items if i["type"] == "learn"] == ["asked"]
    (msg,) = [i["message"] for i in items if i["type"] == "message" and i["message"]["proactive"]]
    assert (msg["reason"], msg["learn_id"], msg["conversation_id"]) == ("name", ln["learn_id"], conv)
    (why,) = c.decisions(message_id=m["message_id"])["decisions"]                       # 消息下的“为什么”
    assert why["chose"] == "「蓝湖诊所」拿不准，先当成你的隐私，换成代号"
    chat(lh, c, conv, "那蓝湖诊所周末开吗")                                               # 这个名字问过了，不再问
    chat(lh, c, conv, "白鹭呢")
    lh.wait(lambda: len(proactive(env, "name")) == 2)
    assert [x["text"].split("」")[0] for x in proactive(env, "name")] == ["「蓝湖诊所", "「白鹭"]
    assert lh.apns.got == []                                                            # 登记了推送令牌，也一条没推
    lh.beat(DAY + timedelta(minutes=30))
    assert env.scalar("SELECT payload->'left' FROM records WHERE kind = 'audit.beat' ORDER BY seq DESC LIMIT 1") == 3
    got = c.learn(ln["learn_id"], answer="yes")
    assert (got["status"], got["line"], got["habit_id"]) == ("yes", "「蓝湖诊所」是你的隐私，发出去以前换成代号", None)
    assert ("机构", ["蓝湖诊所"]) in words(lh).entries and words(lh).pending == ["白鹭"]
    x = judged(env, "蓝湖诊所")[-1]
    assert (x["basis"], x["conversation_id"], x["message_id"], x["why"]) == (
        "said", conv, m["message_id"], "我问你它是不是你身边的，你答了“是”")
    assert c.learn(ln["learn_id"], answer="yes")["status"] == "yes"                      # 再答一样的：原样
    with pytest.raises(ApiError) as err:
        c.learn(ln["learn_id"], answer="no")
    assert err.value.status == 409
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.habit'") == 0      # 不记成习惯


def test_answers_no_and_edit(lh, env):
    """“不是”：写进「不换」，以后照原样发。“改一下再记”：先还当隐私，判断的循环下一次照他那句话归类。"""
    c = lh.client()
    for n in ("白鹭", "灰雁", "青梧"):
        unsure(lh, env, n, "项目")
    conv = uid()
    for n in ("白鹭", "灰雁", "青梧"):
        chat(lh, c, conv, f"{n}怎么样了")
        lh.wait(lambda n=n: [x for x in learns(env) if x["word"] == n])
    by = {x["word"]: x["learn_id"] for x in learns(env)}
    assert c.learn(by["白鹭"], answer="no")["status"] == "no"
    assert words(lh).keep == ["白鹭"] and words(lh).pending == ["灰雁", "青梧"]
    assert judged(env, "白鹭")[-1]["chose"] == "「白鹭」不是你的隐私，以后不换成代号"
    chat(lh, c, conv, "白鹭上线了吗")
    assert "白鹭上线了吗" in lh.cloud.bodies[-1]["messages"][-1]["content"]
    got = c.learn(by["灰雁"], answer="edit", line="灰雁是我们组内部的项目")
    assert (got["status"], got["line"]) == ("edited", "灰雁是我们组内部的项目")
    c.learn(by["青梧"], answer="edit", line="青梧是一个开源的编辑器，谁都能用")
    assert words(lh).pending == ["灰雁", "青梧"]
    lh.local.answers[NAME_SAID] = lambda p: ({"kind": "项目", "verdict": "隐私"} if "我们组内部" in p else {"kind": "软件", "verdict": "公开"})
    out = lh.judge()
    d = words(lh)
    assert ("项目", ["灰雁"]) in d.entries and d.keep == ["白鹭", "青梧"] and d.pending == []
    x = judged(env, "灰雁")[-1]
    assert (x["basis"], x["by"], x["why"], x["prompt"]) == ("said", "model", "你说「灰雁是我们组内部的项目」", names.SAID_VERSION)
    assert out["said"] == 2
    lh.judge()
    assert len(lh.local.asked(NAME_SAID)) == 2                                          # 只归一次类
    # 他已经亲手挪过的：答了也不动
    unsure(lh, env, "松针", "项目")
    chat(lh, c, conv, "松针怎么样了")
    ln = lh.wait(lambda: [x for x in learns(env) if x["word"] == "松针"])[0]
    path = Path(lh.settings.dictionary)
    path.write_text(path.read_text().replace("- 松针（2 次）\n", "").replace("- 张三\n", "- 张三\n- 松针\n"))
    before = handfile.bare(path.read_text())
    c.learn(ln["learn_id"], answer="no")
    assert handfile.bare(path.read_text()) == before


def test_name_questions_do_not_reach_the_habit_learner(lh, env):
    """问名字的那几次不进“以后都这样吗”的提示词（他说过不是他的习惯的那几句），心跳也不把它们当没发的再发一遍。"""
    from local_helper.secretary import learn
    c = lh.client()
    unsure(lh, env, "白鹭", "项目")
    chat(lh, c, uid(), "白鹭怎么样了")
    ln = lh.wait(lambda: learns(env))[0]
    c.learn(ln["learn_id"], answer="no")
    with env.pool.connection() as conn:
        assert learn.heads(conn) == [] and len(names.questions(conn)) == 1


# ───────────── 删除 ─────────────

def test_erase(lh, env):
    """删掉判断时看过的原文：那条决定记录跟着删（词典里那一行是文件，不动）。删对话：在那里问的名字（消息、卡片、答了以后的决定）
    一起删，同步里列出来；从某一轮起删的也一样。"""
    c = lh.client()
    unsure(lh, env, "蓝湖诊所")
    conv = uid()
    chat(lh, c, conv, "你好")
    chat(lh, c, conv, "蓝湖诊所几点开门")
    ln = lh.wait(lambda: learns(env))[0]
    c.learn(ln["learn_id"], answer="yes")
    assert len(judged(env, "蓝湖诊所")) == 2 and ln["turn"] == 2
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn, conn.cursor() as cur:
        ids = erase._turns_from(cur, conv, 2)
        got = {i[1] for i in ids | erase._followers(cur, ids)}
    assert {"chat.learn", "chat.proactive", "chat.decision", "chat.message", "gateway.turn"} <= got
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(conversation=conv), by="测试", screenpipe=None)
    assert learns(env) == [] and env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND ext_id = %s"
                                            " AND erased_by IS NULL", ln["message_id"]) == 0
    assert len(judged(env, "蓝湖诊所")) == 1
    (gone,) = [i["erased"] for i in c.sync(cursor)["items"] if i["type"] == "erased"]
    assert gone["learns"] == [ln["learn_id"]] and ln["message_id"] in gone["messages"]
    t = datetime.fromtimestamp(ms("2026-12-08T08:00:00") / 1000, timezone.utc)
    scope = erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:notes")
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, scope, env.ctx.blobs))["records"]["chat.decision"] == 1
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    assert judged(env) == [] and ("机构", ["蓝湖诊所"]) in words(lh).entries
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s AND erased_by IS NULL", LEARN) == 0


def test_evidence_erased_while_judging(lh, env):
    """正在问模型的时候原文被彻底删了：这一次作废，词典、决定记录都不写。"""
    seen(env, "蓝湖诊所", "周五去蓝湖诊所")
    t = datetime.fromtimestamp(ms("2026-12-08T08:00:00") / 1000, timezone.utc)

    def gone(prompt: str) -> dict:
        erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:notes"),
                      by="测试", screenpipe=None)
        return {"what": "他复查去的诊所", "kind": "机构", "verdict": "隐私"}
    lh.local.answers[JUDGE] = gone
    lh.judge()
    assert judged(env) == [] and words(lh).entries == [("人物", ["张三"])]


def test_model_unavailable_passes_through():
    class Down:
        model = "fake"
        url = None

        def ask(self, *a, **k):
            raise ModelUnavailable("连不上")
    with pytest.raises(ModelUnavailable):
        names.judge(runtime.local(Down()), "x", 1, [], [])


def test_a_server_being_replaced_does_not_stop_the_loop(lh, env):
    """正在换程序的那一刻，/v1/status 回 200，里面没有 loaded：当成这会儿用不了，等着，程序照跑；好了接着判。
    （2026-12-25 夜里：KeyError 让判断名字的循环死了，整个入口跟着退出，两次。）"""
    seen(env, "蓝湖诊所", "周五去蓝湖诊所")
    lh.local.answers[JUDGE] = {"what": "他去的诊所", "kind": "机构", "verdict": "隐私"}
    for broken in ({}, {"service": "basalt", "loading": False, "swap": None}):
        lh.app.model_ok()
        lh.local.status = broken
        assert names.step(lh.app)[1] == names.IDLE and judged(env) == []
        assert "没有" in lh.app.model_down[1] and "这会儿用不了" in lh.app.model_down[1]
    lh.local.status = None
    names.step(lh.app)
    assert [d["detail"]["verdict"] for d in judged(env)] == ["隐私"] and lh.app.model_down is None


@pytest.mark.parametrize("on", [{"cloud_key": "编的"}, {"agy": "/编的/agy"}])
def test_nothing_is_judged_while_nothing_is_sent_out(lh, env, on):
    """云端、agy 都没配：不问模型，连它空不空都不看；他写进词典的照样算，词典坏了照样说。配了哪一样都接着判。"""
    seen(env, "蓝湖诊所", "周五去蓝湖诊所")
    lh.local.answers[JUDGE] = {"what": "他去的诊所", "kind": "机构", "verdict": "隐私"}
    lh.app.s, real = replace(lh.app.s, cloud_key=None, agy=None), lh.ctx.vision._http._transport
    came = []
    lh.ctx.vision._http._transport = httpx.MockTransport(lambda r: came.append(r) or real.handle_request(r))
    book = Path(lh.app.s.dictionary)
    book.write_text(book.read_text() + "\n## 机构\n\n- 他自己写的诊所\n")
    assert names.step(lh.app)[1] == names.IDLE and (came, judged(env)) == ([], [])
    with env.pool.connection() as conn:
        assert ["他自己写的诊所"] in [v for _, v in dictionary.load(conn, book).entries]
    good = book.read_text()
    book.write_text(good.replace("- 张三\n", "- 张三\n少了横线的一行\n"))
    names.step(lh.app)
    assert [m["problem"] for m in outages(env)] == ["dictionary"] and came == []
    book.write_text(good)
    lh.app.s = replace(lh.app.s, **on)
    names.step(lh.app)
    assert [d["detail"]["verdict"] for d in judged(env)] == ["隐私"] and came


def test_judging_gives_way_for_the_whole_turn(lh, env):
    """他问的那一轮还没有结果：模型这一刻空着（一轮的两次请求中间）也不判；判到一半他问了，下一个不接着判。答完了接着。"""
    for i, n in enumerate(["甲木科技", "乙火科技"]):
        seen(env, n, f"{n}的合同", n=5 - i)

    def write(device: str, turn: int, kind: str, ext_id: str, source: str, **more) -> None:
        with env.pool.connection() as conn:
            ledger.append(conn, env.ctx.blobs, device, [ledger.record(kind, ext_id, {"turn": turn, **more}, ledger.now_ms(), source=source)], 1 << 20)
        env.project()

    def asks(turn: int) -> None:
        write(SERVER, turn, MESSAGE, f"m{turn}", ledger.SOURCE, conversation_id="c1", message_id=f"m{turn}", text="编的问话", tz="UTC")

    def answered(turn: int) -> None:
        write(GATEWAY, turn, TURN, f"c1/{turn}", GW_SOURCE, conversation="c1", question="编的问话", status="done")

    def judge(prompt: str) -> dict:
        asks(2)
        return {"what": "客户", "kind": "公司", "verdict": "隐私"}
    lh.local.answers[JUDGE] = judge
    asks(1)
    out, wait = names.step(lh.app)
    assert (out["busy"], wait, lh.local.asked(JUDGE)) == (True, names.BUSY, [])
    answered(1)
    out, wait = names.step(lh.app)
    assert (out["judged"], out["left"], out["busy"], wait) == (1, 1, True, names.BUSY) and len(lh.local.asked(JUDGE)) == 1
    lh.local.answers[JUDGE] = {"what": "客户", "kind": "公司", "verdict": "隐私"}
    assert names.step(lh.app)[0]["judged"] == 0
    answered(2)
    assert names.step(lh.app)[0]["judged"] == 1 and [v for _, v in words(lh).entries] == [["张三"], ["甲木科技"], ["乙火科技"]]
