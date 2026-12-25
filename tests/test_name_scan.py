"""扫名字（projections/name_scan.py）：每条带字的记录切成行、去重，后台让本地模型列出名字，交给判断名字的那一步（gateway.candidates）。
模型是 test_screen_descriptions.py 的假服务；字、名字全是编的。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import DSN, frame, ms, note
from test_screen_descriptions import QWEN, Clock, FakeModel, run, worker
from test_voice import FakeAsr, memo, sha
from test_voice import worker as voice_worker

from local_helper import cli, erase
from local_helper.gateway import candidates
from local_helper.projections import name_scan, request_replay, run_all
from local_helper.projections.registry import REGISTRY
from local_helper.pseudonym import Dictionary

ZONE = "Europe/London"


def lines(env) -> dict[str, list | None]:
    """name_lines：一行字 → 列出的名字（还没扫是 None）。"""
    with env.pool.connection() as conn:
        return {r["line"]: r["names"] and [x["text"] for x in r["names"]] for r in conn.execute("SELECT line, names FROM name_lines")}


def texts(env) -> dict[tuple[str, str], int]:
    """name_texts：（种类，ext_id）→ 几行。"""
    with env.pool.connection() as conn:
        return {(r["kind"], r["ext_id"]): len(r["lines"]) for r in conn.execute("SELECT kind, ext_id, lines FROM name_texts")}


def lister(*names: tuple[str, str]):
    """假模型：提示词里有的名字（名字，类别）都列出来。"""
    def f(prompt: str) -> dict:
        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        return {"names": [{"text": n, "type": t} for n, t in names if n in body]}
    return f


def found(env, d: Dictionary | None = None) -> dict[str, tuple[int, list[str]]]:
    with env.pool.connection() as conn:
        return {c["name"]: (c["count"], c["days"]) for c in candidates(conn, d or Dictionary(), ZONE)}


def test_lines_of():
    assert name_scan.lines_of("  侧边栏 \n\n 12:30 \n 你好  世界\n侧边栏\n€5\n") == ["侧边栏", "你好 世界"]
    long = "甲" * 290 + "。" + "乙" * 20 + "。" + "丙" * 350 + "丁" * 350
    got = name_scan.lines_of(long)
    assert [len(x) for x in got] == [291, 21, 300, 300, 100] and "".join(got) == long


def test_each_line_is_scanned_once_and_feeds_the_candidates(env):
    """同一行字只存一份、只扫一次；名字记在它所在的行上，见过几条记录就是几次，一次就算；程序按尾巴认的单位名也算；号码不算。"""
    side = "联系人\n林晓棠\n周会纪要"
    env.w.upload([frame("2026-12-08T09:00:00", "WeChat", "林晓棠", f"{side}\n林晓棠：周五去青梧科技面试"),
                  frame("2026-12-08T09:00:30", "WeChat", "林晓棠", f"{side}\n林晓棠：订单 88213 到了"),
                  frame("2026-12-09T10:00:00", "WeChat", "群聊", f"{side}\n老潘：在\n明天去宁湖小学开家长会"),
                  {"source": "mac:screen", "kind": "screen.message", "ext_id": "m1", "t_event_ms": ms("2026-12-09T10:01:00"),
                   "payload": {"app": "WeChat", "conversation": "家长群", "actor": "老潘", "body": "周六秋游"}},
                  {"source": "mac:screen", "kind": "screen.ui_event", "ext_id": "click-1", "t_event_ms": ms("2026-12-09T10:02:00"),
                   "payload": {"element_value": "界面事件里的字不扫"}},
                  note("n1", "下周找林晓棠还书", "2026-12-09T08:00:00")])
    env.project()
    assert texts(env) == {("screen.frame", "monitor_3-" + str(ms("2026-12-08T09:00:00"))): 4,
                          ("screen.frame", "monitor_3-" + str(ms("2026-12-08T09:00:30"))): 4,
                          ("screen.frame", "monitor_3-" + str(ms("2026-12-09T10:00:00"))): 6,
                          ("screen.message", "m1"): 3, ("note", "n1"): 1}
    assert set(lines(env)) == {"林晓棠", "联系人", "周会纪要", "林晓棠:周五去青梧科技面试", "林晓棠:订单 88213 到了", "群聊", "老潘:在",
                               "明天去宁湖小学开家长会", "家长群", "老潘", "周六秋游", "下周找林晓棠还书"}
    assert set(lines(env).values()) == {None}

    clock = Clock("2026-12-09T12:00:00")
    model = FakeModel(clock, loaded=QWEN)
    model.names = [lister(("林晓棠", "人物"), ("老潘", "人物"), ("88213", "单号"), ("不在字里的名字", "人物"))]
    d = worker(env, model, clock)
    run(env, d)
    assert len(model.scans) == 1 and "马上要发给云端的大模型" in model.scans[0]          # 字不多：一次扫完
    got = lines(env)
    assert got["林晓棠:周五去青梧科技面试"] == ["林晓棠", "青梧科技"] and got["老潘"] == ["老潘"] and got["联系人"] == []
    assert got["林晓棠:订单 88213 到了"] == ["林晓棠", "88213"]
    assert got["明天去宁湖小学开家长会"] == ["宁湖小学"]                                    # 程序按尾巴认出来的
    assert all("不在字里的名字" not in (v or []) for v in got.values())
    c = found(env)
    assert c["林晓棠"] == (4, ["2026-12-08", "2026-12-09"]) and c["老潘"] == (2, ["2026-12-09"])
    assert c["青梧科技"] == (1, ["2026-12-08"]) and "88213" not in c
    assert "林晓棠" not in found(env, Dictionary(entries=[("人物", ["林晓棠"])]))           # 词典里有的不要
    run(env, d)
    assert len(model.scans) == 1                                                           # 扫过的不再扫

    # 新来的一帧：只扫没见过的那一行；模型正忙着就等它空下来
    env.w.upload([frame("2026-12-09T11:00:00", "WeChat", "林晓棠", f"{side}\n林晓棠：好的")])
    env.project()
    model.in_flight = 1
    run(env, d)
    assert len(model.scans) == 1 and d.note == "扫名字：等模型空下来"
    model.in_flight = 0
    run(env, d)
    assert len(model.scans) == 2 and model.scans[1].split("<<<\n", 1)[1].startswith("林晓棠:好的\n>>>")
    assert next(p for p in env.r.status()["projections"] if p["name"] == "name_scan")["progress"] == {
        "texts": 6, "lines": 13, "scanned": 13, "failed": 0, "named": 7, "waiting_chars": 0}

    # 回答一直不能用：问 3 次，这几行记下哪一类错，不再扫。不记回答的原话：里面可能有一起扫的别的行上的字，那一行删了这里清不到
    env.w.upload([note("n2", "周日和阿岚爬山")])
    env.project()
    model.names = ['{"names": [{"text": "断在'] * 3
    run(env, d)
    assert len(model.scans) == 5
    assert env.scalar("SELECT error FROM name_lines WHERE line = '周日和阿岚爬山'") == "CutOff"
    run(env, d)
    assert len(model.scans) == 5


def test_nothing_is_scanned_while_nothing_is_sent_out(env):
    """云端、agy 都没配：一次都不扫，切好的行留着，状态里说得出为什么没扫（不是做完了）。配了一样，从最新的扫起。"""
    env.w.upload([note("a", "旧的：林晓棠还书", "2026-12-08T09:00:00"), note("b", "新的：老潘出差", "2026-12-08T11:00:00")])
    env.project()
    clock = Clock("2026-12-08T12:00:00")
    model = FakeModel(clock, loaded=QWEN)
    model.names = [lister(("林晓棠", "人物"), ("老潘", "人物"))]
    row = lambda: next(p for p in env.r.status()["projections"] if p["name"] == "name_scan")      # noqa: E731
    env.ctx.sends_out = False
    run(env, worker(env, model, clock))
    assert model.scans == [] and set(lines(env).values()) == {None} and row()["progress"]["scanned"] == 0 and row()["progress"]["lines"] == 2
    assert "先不扫" in row()["waits"] and {p["waits"] for p in env.r.status()["projections"] if p["name"] != "name_scan"} == {None}
    env.ctx.sends_out = True
    run(env, worker(env, model, clock))
    assert row()["waits"] is None and set(found(env)) == {"林晓棠", "老潘"} and model.scans[0].index("老潘") < model.scans[0].index("林晓棠")


def test_erase_takes_the_lines_and_names_with_it(env):
    """彻底删除：被删记录的那一行当场删；别的记录里没有的行连同列出的名字一起删，别处还有的行留着。投影器之后再算一遍，结果一样。"""
    env.w.upload([note("a", "群聊\n联系人 林晓棠\n周五陪蓝湖诊所的韩医生吃饭", "2026-12-08T09:00:00"),
                  note("b", "群聊\n联系人 林晓棠\n好的", "2026-12-08T11:00:00")])
    env.project()
    clock = Clock("2026-12-08T12:00:00")
    model = FakeModel(clock, loaded=QWEN)
    model.names = [lister(("林晓棠", "人物"), ("韩医生", "人物"))]
    run(env, worker(env, model, clock))
    assert set(found(env)) == {"林晓棠", "韩医生", "蓝湖诊所"}
    t = datetime(2026, 12, 8, 9, tzinfo=timezone.utc)
    scope = erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:notes")
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, scope, env.ctx.blobs))["names"] == 1
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    assert set(lines(env)) == {"联系人 林晓棠", "群聊", "好的"} and set(found(env)) == {"林晓棠"}
    assert env.scalar("SELECT count(*) FROM name_lines WHERE line LIKE %s OR names::text LIKE %s", "%韩医生%", "%韩医生%") == 0
    env.project()
    assert set(lines(env)) == {"联系人 林晓棠", "群聊", "好的"} and set(texts(env)) == {("note", "b")}


def test_voice_errand_and_replay(env):
    """口述备忘转好了才扫转出的文字；办事一件一篇；改了切法升版本号，清空重放。"""
    asr = FakeAsr()
    m = memo(env, "v1", "2026-12-08T08:00:00")
    asr.said[sha(m)] = ["明天提醒我给阿岚回电话"]
    env.w.upload([m, {"source": "mac:errand", "kind": "errand.said", "ext_id": "e1/s1", "t_event_ms": ms("2026-12-08T09:00:00"),
                      "payload": {"said": "签证表上的紧急联系人写周砚"}}])
    env.project()
    assert set(texts(env)) == {("errand.doc", "e1")}
    w = voice_worker(env, asr)
    while w.step() == 0:
        env.project()
    env.project()
    assert set(texts(env)) == {("errand.doc", "e1"), ("voice.transcript", "v1")}
    assert "明天提醒我给阿岚回电话" in lines(env) and "签证表上的紧急联系人写周砚" in lines(env)
    with env.pool.connection() as conn:
        assert conn.execute("SELECT seqs FROM name_texts WHERE kind = 'errand.doc'").fetchone()["seqs"] == [
            env.scalar("SELECT seq FROM records WHERE source_id = 'mac:errand'")]
        request_replay(conn, "name_scan")
    env.project()
    assert set(texts(env)) == {("errand.doc", "e1"), ("voice.transcript", "v1")} and set(lines(env).values()) == {None}


def test_lines_that_failed_are_scanned_again_on_retry(env, monkeypatch, capsys):
    """三次都没答成的那几行记着错，不再扫；local-helper retry name_scan 放回去，后台接着扫。扫成了的不重扫。"""
    env.w.upload([note("n1", "周日和阿岚爬山"), note("n2", "晚上去青梧科技面试")])
    env.project()
    clock = Clock("2026-12-09T12:00:00")
    model = FakeModel(clock, loaded=QWEN)
    model.names = ['{"names": [{"text": "断在'] * 3
    w = worker(env, model, clock)
    run(env, w)
    assert lines(env) == {"周日和阿岚爬山": None, "晚上去青梧科技面试": None} and len(model.scans) == 3
    env.w.upload([note("n3", "给小满买书")])
    env.project()
    model.names = [lister(("阿岚", "人物"), ("小满", "人物"))] * 5
    run(env, w)
    assert lines(env) == {"周日和阿岚爬山": None, "晚上去青梧科技面试": None, "给小满买书": ["小满"]} and len(model.scans) == 4
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    cli.main(["retry", "name_scan"])
    assert "2 行" in capsys.readouterr().out
    run(env, w)
    assert lines(env) == {"周日和阿岚爬山": ["阿岚"], "晚上去青梧科技面试": ["青梧科技"], "给小满买书": ["小满"]} and len(model.scans) == 5


def test_a_memo_sent_again_leaves_none_of_its_old_words(env):
    """备忘重发了一版（声音、开始的时间都变了），扫名字的落后着、先轮到新的一版：以前转出的字不留在 name_lines 里，彻底删除够得着。"""
    asr = FakeAsr()
    old = memo(env, "M-1", "2026-12-08T09:05:00")
    asr.said[sha(old)] = ["我欠阿岚三千块没还"]
    env.w.upload([old])
    env.project()
    v = voice_worker(env, asr)
    v.step()
    env.project()
    assert "我欠阿岚三千块没还" in lines(env)
    new = memo(env, "M-1", "2026-12-08T11:05:00", captured="2026-12-08T11:05:00")
    asr.said[sha(new)] = ["改成说别的事情"]
    env.w.upload([note("a", "一条笔记甲"), note("b", "一条笔记乙")])
    env.w.upload([new])
    run_all(env.pool, env.ctx, [p for p in REGISTRY if p.name != "name_scan"])
    v.step()
    run_all(env.pool, env.ctx, [p for p in REGISTRY if p.name == "name_scan"], limit=1)
    env.project()
    assert set(lines(env)) == {"一条笔记甲", "一条笔记乙", "改成说别的事情"}


def test_candidates_merge_member_counts_and_keep_nicknames_listed_as_persons(env):
    """判断名字的候选：群名带不带人数（「青栎发货群(6)」「青栎发货群（6）」「青栎发货群」）是一个名字；和软件同名的小名列成人物过的要判断，
    只当牌子列的不要；开头是县名、中间带「农业农村」的局名也进候选（以前被村名的规则切开，算不上一个名字）。"""
    env.w.upload([frame("2026-12-09T10:00:00", "WeChat", "青栎发货群(6)", "青栎发货群(6)\n小周：发了"),
                  note("n1", "周六带小米去游泳", "2026-12-09T08:00:00"),
                  note("n2", "小米手机降价了", "2026-12-09T08:10:00"),
                  note("n3", "岚溪县农业农村局来电话", "2026-12-09T08:20:00"),
                  note("n4", "问一下青栎发货群（6）里的人", "2026-12-09T08:30:00")])
    env.project()
    clock = Clock("2026-12-09T12:00:00")
    model = FakeModel(clock, loaded=QWEN)

    def names(prompt: str) -> dict:
        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        got = [{"text": "青栎发货群(6)", "type": "账号"}] if "青栎发货群(6)" in body else []
        got += [{"text": "青栎发货群（6）", "type": "账号"}] if "青栎发货群(6)里" in body else []
        got += [{"text": "小米", "type": "人物"}] if "带小米" in body else []
        got += [{"text": "小米", "type": "公司"}] if "小米手机" in body else []
        return {"names": got + [{"text": "岚溪县农业农村局", "type": "机构"}] * ("农业农村局" in body)}
    model.names = [names]
    run(env, worker(env, model, clock))
    c = found(env)
    assert c["青栎发货群"][0] >= 2 and not any("(6)" in n or "（6）" in n for n in c)
    assert "小米" in c and "岚溪县农业农村局" in c
    assert "小米" not in found(env, Dictionary(entries=[("人物", ["小米"])]))
