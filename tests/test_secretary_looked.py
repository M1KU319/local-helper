"""检查清单的一条看到哪儿了（secretary/looked.py）：晚到的、晚写出来的至少给它看过一次，给过的不再给，放不下的下次接着给。
真的 uvicorn + 真的数据库；本地模型是假的。话全是编的。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from conftest import frame, note
from test_secretary import CHECK, Lh
from test_secretary_proactive import local
from test_voice import FakeAsr, memo, sha, worker

from local_helper.embedder import EmbedderError
from local_helper.projections import screen, touch
from local_helper.secretary import AUDIT_CHECK, SERVER, ledger
from local_helper.secretary.heartbeat import TEMPLATE, load_checklist

NINE = local(2027, 3, 3, 9)


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.client()
    h.beat(NINE)                                             # 建清单
    items(h, "- 每小时：有没有要我回的消息")
    h.local.keywords = ["回我"]
    yield h
    h.stop()


def items(lh, *lines: str) -> None:
    (lh.tmp / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n" + "\n".join(lines) + "\n"))


def at(minutes: int) -> datetime:
    """九点以后多少分钟。"""
    return NINE + timedelta(minutes=minutes)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def said(env, ext_id: str, text: str, t: datetime) -> int:
    """手机送来一条，收进检索。返回编号。"""
    env.w.upload([note(ext_id, text, iso(t))])
    env.project()
    return env.scalar("SELECT max(seq) FROM records WHERE ext_id = %s", ext_id)


def look(lh, minutes: int) -> tuple[dict, str]:
    """那时心跳一次：看这一条的留底，给模型看的资料。"""
    lh.beat(at(minutes))
    lh.env.project()
    a = lh.env.scalar("SELECT payload FROM records WHERE kind = 'audit.check' ORDER BY seq DESC LIMIT 1")
    return a, lh.local.asked("从他的个人记录里查到的资料")[-1].split("他这次的问题：")[1].split("资料里已经认出")[0]


def seqs(a: dict) -> list[int]:
    return [x["seq"] for x in a["found"]]


def segment(env, t: datetime, text: str, app: str = "Safari", window: str = "网页", n: int = 1) -> int:
    """屏幕上的一段（n 帧，隔 20 秒）。返回第一帧的编号。"""
    env.w.upload([frame(iso(t + timedelta(seconds=20 * i)), app, window, text) for i in range(n)])
    env.project()
    return env.scalar("SELECT seq FROM records WHERE kind = 'screen.frame' AND t_event = %s", t)


def describe(conn, first: int, what: str) -> None:
    """后台给这一段写好了描述（describe.py 存的样子）。"""
    s = conn.execute("SELECT * FROM screen_segments WHERE frame_seqs[1] = %s", (first,)).fetchone()
    conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, app, window_name, what, details, entities, category, model, prompt,"
                 " image_width, image_seqs, took_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '{}', '{}', '其他', 'm', 'p', 1, '{}', 1)",
                 (*(s[k] for k in ("source_id", "ext_id", "frame_seqs", "t_start", "t_end", "app", "window_name")), what))
    touch(conn, ["search", "vectors"], s["source_id"], screen.bucket_of(s["t_start"]))


def summarize(conn, hour: datetime, text: str) -> None:
    """后台写好了这一小时的总结。"""
    conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks, entities, model, prompt, took_ms)"
                 " VALUES ('mac:screen', 'hour', %s, %s, %s, 0, 1, 'b', %s, '[]', '{}', 'm', 'p', 1)", (hour, hour + timedelta(hours=1), hour.date(), text))
    touch(conn, ["search", "vectors"], "mac:screen", screen.bucket_of(hour))


def test_what_comes_late_is_shown_once(lh, env):
    """9:27 发生、9:33 才收到的，9:30 那次看不到，10:30 那次要看到；给过的，下一次不再给。"""
    look(lh, 30)
    late = said(env, "late", "合同今天要回我，别忘了", at(27))
    plain = said(env, "late2", "房东：明早能不能去看一下水管", at(28))          # 一个关键词都对不上，照意思搜到
    ontime = said(env, "ontime", "晚饭回我一声", at(50))
    lh.local.span = (iso(at(30)), iso(at(31)))                                 # 模型把时间读错了：从哪儿看起不靠它
    a, shown = look(lh, 90)
    assert sorted(seqs(a)) == sorted([late, plain, ontime]) and "合同今天要回我" in shown
    assert datetime.fromisoformat(a["since"]) == at(27) and datetime.fromisoformat(a["plan"]["from"]) == at(27)
    assert "（只看 03-03 09:27 以后的）" in lh.local.asked("定下怎么查")[-1] and "上次看是 3 月 3 日（星期三）09:27" in lh.local.asked(CHECK)[-1]
    lh.local.span = (None, None)
    late3 = said(env, "late3", "快递员：下午回我电话", at(20))                     # 又来一条更早的：往回看，给过的那三条不跟着出来
    a, _ = look(lh, 150)
    assert seqs(a) == [late3] and datetime.fromisoformat(a["since"]) == at(20)
    a, shown = look(lh, 210)
    assert a["found"] == [] and "（没有查到）" in shown and datetime.fromisoformat(a["since"]) == at(150)


def test_words_written_later_are_shown_when_they_come(lh, env):
    """录音晚转成文字、屏幕片段晚写好描述、总结晚写出来：写出来以后的那一次给它看，从那件事发生的时候看起。"""
    m, first = memo(env, "m", iso(at(5))), segment(env, at(10), "群聊窗口")
    env.w.upload([m])
    env.project()
    a, _ = look(lh, 30)
    assert seqs(a) == [first]                                                  # 只有还没描述的那一段
    asr = FakeAsr()
    asr.said = {sha(m): ["李四说周五以前要回我"]}
    worker(env, asr).step()
    env.project()
    a, shown = look(lh, 90)
    assert "李四说周五以前要回我" in shown and [x["kind"] for x in a["found"]] == ["voice.transcript"] and datetime.fromisoformat(a["since"]) == at(5)
    with env.pool.connection() as conn:
        describe(conn, first, "群里小王问周末去不去，等着回我")
    env.project()
    a, shown = look(lh, 150)
    assert "群里小王问周末去不去" in shown and seqs(a) == [first] and datetime.fromisoformat(a["since"]) == at(10)
    with env.pool.connection() as conn:
        summarize(conn, NINE, "九点多在回群里的消息")
    env.project()
    a, shown = look(lh, 210)
    assert "九点多在回群里的消息" in shown and [x["kind"] for x in a["found"]] == ["screen.hour"] and datetime.fromisoformat(a["since"]) == NINE
    a, _ = look(lh, 270)
    assert a["found"] == []


def test_words_being_written_while_it_looks_come_next_time(lh, env):
    """写描述的那个事务先开始、看完以后才提交；写好了、检索还没收进去：都还没看到，下一次要给。"""
    first, second = segment(env, at(10), "群聊窗口"), segment(env, at(21), "另一个窗口", window="别的")
    with env.pool.connection() as conn:
        describe(conn, first, "小王等着回我")                                   # 时刻是这时的，还没提交
        look(lh, 30)
    env.project()
    with env.pool.connection() as conn:
        describe(conn, second, "小赵也等着回我")                                # 提交了，投影器还没走到
    a, shown = look(lh, 90)
    assert "小王等着回我" in shown and datetime.fromisoformat(a["since"]) == at(10)
    a, shown = look(lh, 150)
    assert "小赵也等着回我" in shown and datetime.fromisoformat(a["since"]) == at(21)
    assert look(lh, 210)[0]["found"] == []


def test_a_record_the_search_has_not_reached_yet_comes_next_time(lh, env):
    """收到了、投影器还没走到的：照它走到哪儿算，不照总账最后一条。"""
    env.w.upload([note("n", "合同要回我", iso(at(20)))])
    a, _ = look(lh, 30)
    assert a["found"] == []
    a, shown = look(lh, 90)
    assert "合同要回我" in shown and datetime.fromisoformat(a["since"]) == at(20)


def test_what_does_not_fit_comes_round_again(lh, env):
    """对上的多，一次放不下（一条占一段）：没放进去的下次接着给，每一条正好给一次，中间不丢。"""
    for i in range(90):
        env.w.upload([note(f"n{i}", f"第 {i} 件，回我：" + f"事情{i}的细节{i * 7919}，" * 40, iso(at(1) + timedelta(seconds=10 * i)))])
    env.project()
    got, n = [], 0
    while (a := look(lh, 30 + 60 * n)[0])["left"] or n == 0:
        assert len(a["found"]) > 20 and datetime.fromisoformat(a["since"]) <= at(16)
        got, n = got + seqs(a), n + 1
    got += seqs(a)
    assert n >= 1 and len(got) == len(set(got)) == 90
    assert look(lh, 30 + 60 * (n + 1))[0]["found"] == []


def test_a_segment_that_grew_is_shown_again(lh, env):
    first = segment(env, at(25), "回我：第一屏")
    assert seqs(look(lh, 30)[0]) == [first]
    env.w.upload([frame(iso(at(26)), "Safari", "网页", "回我：第二屏刚出来的")])
    env.project()
    a, shown = look(lh, 90)
    assert seqs(a) == [first] and "第二屏刚出来的" in shown
    assert look(lh, 150)[0]["found"] == []


def test_a_new_version_is_shown_again(lh, env):
    old = said(env, "n", "改到周五回我", at(20))
    assert seqs(look(lh, 30)[0]) == [old]
    new = said(env, "n", "改到周六回我", at(20))
    a, shown = look(lh, 90)
    assert seqs(a) == [new] and "改到周六回我" in shown and datetime.fromisoformat(a["since"]) == at(20)


def test_not_further_back_than_seven_days_before_the_last_look(lh, env):
    look(lh, 30)
    said(env, "old", "八天前的，回我", at(30) - timedelta(days=8))
    new = said(env, "new", "六天前的，回我", at(30) - timedelta(days=6))
    a, _ = look(lh, 90)
    assert seqs(a) == [new] and datetime.fromisoformat(a["since"]) == at(30) - timedelta(days=6)


def test_what_was_there_before_the_first_look_is_not_dug_up(lh, env):
    """头一次只看一个周期以内的；后来往回看，那以前就在检索里的不算新的。"""
    said(env, "past", "昨天的旧事，回我", at(-600))
    a, _ = look(lh, 30)
    assert a["found"] == [] and datetime.fromisoformat(a["since"]) == at(-30)
    late = said(env, "late", "前天的，回我", at(-2000))
    a, _ = look(lh, 90)
    assert seqs(a) == [late]


def test_days_ahead_are_given_every_time(lh, env):
    """「明天有什么安排」：日历上的、以前说到那天的，早就给过也要给；过完了的日程不再给。"""
    items(lh, "- 每小时：明天有什么安排")
    lh.local.keywords = []
    day = (NINE + timedelta(days=1)).replace(hour=0)
    lh.local.span = (iso(day), iso(day + timedelta(days=1)))

    def event(i: str, title: str, t: datetime) -> dict:
        return {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": i, "t_event_ms": ledger.ms(t), "t_event_end_ms": ledger.ms(t + timedelta(minutes=30)),
                "payload": {"title": title, "start_ms": ledger.ms(t), "end_ms": ledger.ms(t + timedelta(minutes=30))}}
    env.w.upload([event("a", "早会", at(-5)), event("b", "看牙", day + timedelta(hours=10)), note("n", "4 号来搬沙发", iso(at(-3000)))])
    env.project()
    assert "看牙" in look(lh, 30)[1]
    for m in (90, 150):
        shown = look(lh, m)[1]
        assert "看牙" in shown and "4 号来搬沙发" in shown and "早会" not in shown


def test_a_record_kept_before_this_was_counted_by_time(lh, env):
    """旧的留底没写看到哪儿：照上次看的时刻算，不把七天里的都当新的。"""
    said(env, "old", "上次看以前的，回我", at(10))
    (item,) = load_checklist(lh.tmp / "检查清单.md")
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(AUDIT_CHECK, f"{item.id}/1", {"item_id": item.id, "found": [], "tell": False, "error": None}, ledger.ms(at(30)))], 1 << 20)
    new = said(env, "new", "上次看以后的，回我", at(40))
    a, _ = look(lh, 90)
    assert seqs(a) == [new] and datetime.fromisoformat(a["since"]) == at(30)


def test_a_look_that_failed_does_not_count(lh, env):
    n = said(env, "n", "合同要回我", at(20))
    ok, lh.local.answers[CHECK] = lh.local.answers[CHECK], "写到一半"
    a, _ = look(lh, 30)
    assert a["error"]
    lh.local.answers[CHECK] = ok
    assert n in seqs(look(lh, 60)[0])                                          # 另有一条是秘书说看清单出错了的


def test_without_search_by_meaning_what_it_could_have_found_comes_next_time(lh, env, monkeypatch):
    """按意思搜没做成的那一次，关键词对不上的没有机会：下一次还给。给过的不重复。"""
    look(lh, 30)
    a1, a2 = said(env, "a", "房东：明早能不能去看一下水管", at(40)), said(env, "b", "合同要回我", at(41))

    def broken(q):
        raise EmbedderError("连不上")
    monkeypatch.setattr(env.embedder, "embed_query", broken)
    assert seqs(look(lh, 90)[0]) == [a2]
    monkeypatch.undo()
    assert seqs(look(lh, 150)[0]) == [a1]
    assert look(lh, 210)[0]["found"] == []


def test_what_did_not_fit_is_not_forgotten_when_search_by_meaning_fails(lh, env, monkeypatch):
    """上次按意思搜到、没放下的，这次按意思搜没做成：接着留着，不能当看过了。"""
    n = said(env, "a", "房东：明早能不能去看一下水管", at(20))
    (item,) = load_checklist(lh.tmp / "检查清单.md")
    mark, left = {"seq": env.scalar("SELECT max(seq) FROM records"), "at": env.scalar("SELECT now()").isoformat()}, [{"n": 9, "kind": "note", "seq": n, "t": at(20).isoformat()}]
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(AUDIT_CHECK, f"{item.id}/1", {
            "item_id": item.id, "found": [], "upto": {**mark, "meaning": mark}, "left": left, "tell": False, "error": None}, ledger.ms(at(30)))], 1 << 20)
    env.project()

    def broken(q):
        raise EmbedderError("连不上")
    monkeypatch.setattr(env.embedder, "embed_query", broken)
    a, _ = look(lh, 90)
    assert a["found"] == [] and [x["seq"] for x in a["left"]] == [n]
    monkeypatch.undo()
    a, _ = look(lh, 150)
    assert seqs(a) == [n] and a["left"] == [] and look(lh, 210)[0]["found"] == []


def test_the_first_look_without_search_by_meaning(lh, env, monkeypatch):
    """头一次看就没做成按意思搜：关键词对不上的，下一次照样给；头一次本来就不看的旧事，不跟着翻出来。"""
    said(env, "old", "五天前的旧事：房东来看过水管", at(-5 * 24 * 60))
    a1, a2 = said(env, "a", "房东：明早能不能去看一下水管", at(20)), said(env, "b", "合同要回我", at(21))

    def broken(q):
        raise EmbedderError("连不上")
    monkeypatch.setattr(env.embedder, "embed_query", broken)
    assert seqs(look(lh, 30)[0]) == [a2]
    monkeypatch.undo()
    a3 = said(env, "c", "快递员：放门口了", at(40))
    assert sorted(seqs(look(lh, 90)[0])) == [a1, a3]
    assert look(lh, 150)[0]["found"] == []


def test_the_first_look_without_search_by_meaning_and_nothing_to_look_at(lh, env, monkeypatch):
    said(env, "old", "五天前的旧事：房东来看过水管", at(-5 * 24 * 60))

    def broken(q):
        raise EmbedderError("连不上")
    monkeypatch.setattr(env.embedder, "embed_query", broken)
    assert look(lh, 30)[0]["found"] == []
    monkeypatch.undo()
    new = said(env, "new", "快递员：放门口了", at(40))
    assert seqs(look(lh, 90)[0]) == [new]
