"""装新版的那一刻：库是 2026-12-25 装着的那一版留下的（tests/vectors/installed-before.json：那一版走真的入口、真的后台、真的关卡写的，话全是编的），
新版起来以后，他以前定的、说过的、记下的，一样不变；不推一遍旧消息，不拿旧的再问模型，索引不重算；
拿着这些旧记录，心跳的每一步、每周的数、他能打开的每一页、每一张没答的卡片都走得通，哪里都不出错。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from test_secretary import CHECK, FOLLOWUP, LEARN, LOCAL_ANSWER, WHICH, Lh, uid
from test_secretary_why import ask, given

from local_helper.projections import request_replay
from local_helper.secretary import client, consent, decisions, ledger, period, why
from local_helper.secretary.client import follow

DAY = 86_400_000


def today(raw: str) -> dict:
    """整天整天地挪到此刻以前（不到一天），时间照旧。"""
    on = -(-(ledger.now_ms() - json.loads(raw)["now_ms"]) // DAY) * DAY - DAY
    raw = re.sub(r"(?<![\w-])1[78]\d{11}(?!\d)", lambda m: str(int(m[0]) + on), raw)
    raw = re.sub(r"\b20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:[+-]\d\d:\d\d)?", lambda m: (datetime.fromisoformat(m[0]) + timedelta(milliseconds=on)).isoformat(), raw)
    (week,) = [r["payload"] for r in json.loads(raw)["tables"]["records"] if r["kind"] == "audit.weekly"]           # 每周的数按哪一周编号
    return json.loads(raw.replace(week["week"], f"{datetime.fromisoformat(week['from']):%G-W%V}"))


FIRST = ("devices", "sources", "batches", "records")          # 别的表指着它们


@pytest.fixture()
def raw(request, monkeypatch) -> str:
    """录制当周的周六，或周日刚过午夜。旧记录不用随跑测日期漂移。
    只在本向量同步签名双方及业务钟。配对、签名、额度和到期检查照常执行。
    test_memory_old_rows.py 自带 raw，不改它的钟。
    """
    raw = (Path(__file__).parent / "vectors" / "installed-before.json").read_text()
    at = datetime.fromtimestamp(json.loads(raw)["now_ms"] / 1000, timezone.utc) + getattr(request, "param", timedelta(hours=1))
    start = Lh.start

    def start_at(lh):
        lh.now = at
        lh.app.clock = at.timestamp
        start(lh)

    monkeypatch.setattr(Lh, "start", start_at)
    monkeypatch.setattr(ledger, "now_ms", lambda: int(at.timestamp() * 1000))
    monkeypatch.setattr(client, "now_ms", ledger.now_ms)
    monkeypatch.setattr(period, "today", at.date)
    return raw


@pytest.fixture()
def was(env, tmp_path, raw) -> dict:
    """库是那一版留下的样子，新版还没起来。向量没留，填一个假的。"""
    was = today(raw)
    # 他的总账里没有问过的「以后都这样吗」（2026-12-25 数过，装以前再数一次），没有搬它们的代码：这里的几张写成现在的样子，别的旧记录照原样
    lines = {r["ext_id"]: r["payload"]["target"]["line"] for r in was["tables"]["records"] if r["kind"] == "chat.correction"}
    for p in (r["payload"] for r in was["tables"]["records"] if r["kind"] == "chat.learn" and r["payload"].get("point") not in (decisions.NAME, decisions.CLOUD)):
        p |= {"of": [p["correction_id"]], "about": f"{p['point']}/{p['action']}", "covers": None, "matters": [lines[p["correction_id"]]], "stays": None, "over": [], "cites": [], "effect": None}
    for r in was["tables"]["chunks"]:
        r["embedding"] = "[1" + ",0" * (was["dim"] - 1) + "]"
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("DELETE FROM projections")
        for t in sorted(was["tables"], key=lambda t: (t not in FIRST, FIRST.index(t) if t in FIRST else 0, t)):
            rows = was["tables"][t]
            cols = sql.SQL(", ").join(map(sql.Identifier, rows[0]))
            conn.execute(sql.SQL("INSERT INTO {t} ({c}) OVERRIDING SYSTEM VALUE SELECT {c} FROM jsonb_populate_recordset(NULL::{t}, %s) ON CONFLICT DO NOTHING").format(
                t=sql.Identifier(t), c=cols), (Jsonb(rows),))
        for s in conn.execute("SELECT d.refobjid::regclass::text AS t, a.attname AS c, pg_get_serial_sequence(d.refobjid::regclass::text, a.attname) AS s FROM pg_class q"
                              " JOIN pg_depend d ON d.objid = q.oid AND d.deptype IN ('a', 'i') JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid"
                              " WHERE q.relkind = 'S'").fetchall():
            conn.execute(sql.SQL("SELECT setval({}, (SELECT coalesce(max({}), 0) + 1 FROM {}))").format(sql.Literal(s["s"]), sql.Identifier(s["c"]), sql.Identifier(s["t"])))
    return was


@pytest.fixture()
def start(env, tmp_path, was):
    """新版起来（先有库和他的几个文件，再有它）。"""
    up = []

    def go(**settings) -> Lh:
        for name, text in was["files"].items():
            (tmp_path / name).write_text(text)
        up.append(Lh(env, tmp_path, **settings))
        return up[-1]
    yield go
    for h in up:
        h.stop()


def rows(env, after: int = 0) -> list[dict]:
    with env.pool.connection() as conn:
        return conn.execute("SELECT kind, ext_id, payload FROM records WHERE seq > %s ORDER BY seq", (after,)).fetchall()


def counts(env) -> dict:
    return {t: env.scalar(f"SELECT count(*) FROM {t}") for t in ("search_docs", "chunks", "name_texts", "chat_turns")}


def test_nothing_he_had_changes_when_it_starts(env, was, start):
    top, index = env.scalar("SELECT max(seq) FROM records"), counts(env)
    lh = start()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.told' AND seq > %s", top))
    lh.app.read_errands()
    lh.app.hear_typed()
    lh.app.sync_memory()
    lh.app.fill_memory()
    env.project()

    # 写进总账的只有三样：以前的每一轮都算告诉过了；清单上以前认过的几行，答案照旧，去掉了的那一行也在；每周的数添上空的一样，别的一个字不差
    new = rows(env, top)
    assert [r["kind"] for r in new].count("audit.told") == index["chat_turns"] + 1 and {r["kind"] for r in new} == {"audit.told", "audit.typed", "audit.weekly"}
    weeks = [r["payload"] for r in rows(env) if r["kind"] == "audit.weekly"]
    assert len(weeks) == 2 and "pushed" not in weeks[0] and weeks[1] == {**weeks[0], "pushed": []}
    lines = {r["payload"]["line"]: (r["payload"]["stay"], r["payload"]["gone"]) for r in new if r["kind"] == "audit.typed"}
    assert lines == {"大提琴修好了没有": (False, False), "合同签了没有，这件事别告诉别人": (True, False), "体检报告出了没有，这件事别告诉别人": (True, True)}
    # 不推，不说，不拿旧的问模型，云端一次都没叫
    assert not lh.apns.got and not lh.local.prompts and not lh.cloud.calls

    # 授权、他说过别往外说的在哪儿、记着的
    with env.pool.connection() as conn:
        assert {k: {x: v[x] for x in ("send", "seq", "changed_ms")} for k, v in consent.now(conn).items()} == was["grants"]
        # 旧版 hush=False 没有结构化复核凭据。保留所有旧保护，旧记忆的每一版只在本机使用。
        memories = [r for r in was["tables"]["records"] if r["kind"] in ("chat.fact", "chat.habit")]
        assert memories and all("privacy_version" not in r["payload"] for r in memories)
        assert set(consent.ever(conn, "").split("、")) == set(was["ever"].split("、")) | {"记住的事"}
        assert sorted((n, kind, mid, line, stay) for (kind, mid), versions in consent.written(conn).items() for n, line, stay in versions) == [
            (r["seq"], r["kind"], r["ext_id"], r["payload"]["line"], True) for r in memories]
        assert {x.line for x in consent.secrets(conn) if x.kind == "checklist"} == {"合同签了没有，这件事别告诉别人", "体检报告出了没有，这件事别告诉别人"}
        old = next(r["payload"] for r in rows(env) if r["kind"] == "chat.proactive" and r["payload"].get("check_id"))
        assert old["seen"]["checks"] and consent.UNCLEAR not in consent.unpack(old["seen"])          # 看清单说的一句，认得出是照哪一行说的
        assert consent.pack(consent.unpack(old["seen"])) == old["seen"]
    c = lh.client()
    # App 额外展示撤销的结构化策略，不能混入在用清单或恢复每天 15 次。
    entries = c.memory()
    assert {m["id"]: m["line"] for m in entries if m["status"] == "active"} == was["memory"]
    revoked, = [m for m in entries if m["status"] != "active"]
    assert (revoked["id"], revoked["line"], revoked["status"], revoked["removed_by"]) == ("h5", "每天最多找我 15 次", "removed", "app")
    assert (revoked["ban"]["daily"], revoked["ban"]["applicability"]) == (15, "revoked")
    assert revoked["ban_state"]["daily"] == 3 and not revoked["ban_state"]["today"] and not revoked["ban_state"]["limit_today"]
    # App 里看到的：对话、每一轮、提醒，以前有的几项一个字不差
    now = [x for x in c.sync("0")["items"]]
    assert len(now) == len(was["synced"]["items"])
    for a, b in zip(was["synced"]["items"], now):
        x, y = a[a["type"]], b[b["type"]]
        assert (a["seq"], {k: y.get(k) for k in x if x[k] != y.get(k)}) == (b["seq"], {})
    day = re.compile(r"\d+ 月 \d+ 日")
    assert [day.sub("", d["chose"]) for d in c.decisions()["decisions"]] == [day.sub("", x) for x in was["decisions"]]

    # 索引不重算：版本没升，条数不变，每一样都接着原来的地方
    assert counts(env) == index
    with env.pool.connection() as conn:
        assert {r["name"]: r["version"] for r in conn.execute("SELECT name, version FROM projections")} == {r["name"]: r["version"] for r in was["tables"]["projections"]}


def test_the_index_would_read_the_same(env, was):
    """版本不升，得是一样的总账投出来一样的字：从头重算一遍，和那一版算的一条一条对（每周的数里写着日期，挪过天，切好的词不比）。"""
    def docs() -> list:
        with env.pool.connection() as conn:
            return conn.execute("SELECT to_jsonb(d) - 'doc_id' - 'id' - CASE WHEN d.kind = 'audit.weekly' THEN 'tokens' ELSE '' END AS d FROM search_docs d ORDER BY d.kind, d.ext_id, to_jsonb(d)::text").fetchall()
    before = docs()
    with env.pool.connection() as conn:
        request_replay(conn, "search")
    env.project()
    assert docs() == before and any(r["d"]["kind"] == "errand.doc" for r in before)


def test_what_was_done_before_is_not_told_after_a_second_start(env, tmp_path, was, start):
    """装上以后再重启一次：什么都不再补记。"""
    lh = start()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.told'"))
    lh.app.hear_typed()
    lh.stop()
    top = env.scalar("SELECT max(seq) FROM records")
    again = start()
    again.app.hear_typed()
    assert not rows(env, top) and not again.apns.got and not again.local.prompts


def explain(lh, c, text: str, of: str, *, prefix: bool = False):
    """假 Agent 只从实际收到的页里选号。查不到就翻页，不能让程序按问句重排。"""
    def select(prompt):
        hits = [n for n, label in given(prompt).items() if (label.startswith(of) if prefix else of in label)]
        return {"is": why.ONE, "n": hits[:1]} if hits else {"is": why.NEXT, "n": []}

    lh.local.answers[WHICH] = select
    conv = uid()
    answer = follow(c.send(conv, uid(), text))
    assert answer["end"]["type"] == "done", answer["end"]
    rec = c.turn(conv, 1)["record"]
    assert rec["stay"] == "why" and rec["answer"] == answer["text"] and not lh.cloud.calls
    assert rec["why_pages"][-1]["raw"]["is"] == why.ONE
    assert all(p["raw"] == {"is": why.NEXT, "n": []} for p in rec["why_pages"][:-1])
    lines = re.findall(r"(?m)^\[\d+\] 我当时的依据｜(.*)$", lh.local.asked(LOCAL_ANSWER)[-1])
    return lines, rec


def test_what_it_decided_before_can_be_explained(env, was, start):
    """那一版写下的决定，问为什么，说的就是那时写下的依据；没写过依据的（命令行建的提醒），说没有留下。App 里每一条都带着怎样能改，或者没有这一句。"""
    lh = start()
    lh.judge()                                          # 词典补好了才答得了
    c, old = lh.client(), {r["seq"]: r["payload"] for r in was["tables"]["records"] if r["kind"] == "chat.decision"}
    last = {r["payload"]["reminder_id"]: r["payload"] for r in was["tables"]["records"] if r["kind"] == "chat.reminder"}
    texts = {i: p["text"] for i, p in last.items()}
    paged = False
    for rid, text in texts.items():
        whys = [old[k]["why"] for k in sorted(old) if old[k]["reminder_id"] == rid]
        lines, rec = explain(lh, c, f"{text}那条你为什么这样定", of=f"提醒「{text}」", prefix=True)
        assert rec["why_of"]["of"] == [{"kind": "chat.reminder", "id": rid}]
        paged |= len(rec["why_pages"]) > 1
        if whys:
            (line,) = [x for x in lines if x.startswith(f"提醒「{text}」。")]
            at = [line.index(f"（当时的依据：{w}）") for w in whys]
            assert at == sorted(at) and rec["stay"] == "why"
            assert ("现在：取消了" in line) == (last[rid]["status"] == "cancelled")
        else:
            assert text == "关火" and (lines, rec["stay"]) == (["提醒「关火」：这件事没有留下为什么的记录"], "why")
    assert paged
    for question, of_, words in (("你为什么记着我妈妈叫陈桂芳", "记着的关于他的事「妈妈叫陈桂芳」", ["那句话里告诉我的"]),
                                 ("你为什么告诉我大提琴修好了没有", "主动跟他说的「大提琴可以去取了。」", ["从你的资料里找到的："])):
        lines, _ = explain(lh, c, question, of_)
        assert all(any(w in x for x in lines) for w in words), (question, lines)

    # 清单保留原顺序，改动紧随对应决定。聚焦提问字段由看到真实依据的 Agent 完成。
    focused = "职业填会计，因为你把学生改成了会计。"

    def describe(prompt):
        assert "「职业」填「会计」" in prompt and "说的「我是会计」" in prompt and "你改了：从「学生」改成「会计」" in prompt
        return {"points": [], "open": [], "answer": focused}

    lh.local.answers[LOCAL_ANSWER] = describe
    lines, rec = explain(lh, c, "帮我填签证那次，你职业那一格为什么这样填", "替他办的「")
    assert rec["why_of"]["of"] == [{"kind": "errand.doc", "id": "2026-12-20-153012"}]
    line = lines[0]
    assert line.startswith("你让我办的那件事。")
    assert line.index("「住处」填") < line.index("「职业」填「会计」") < line.index("你改了：") < line.index("「紧急联系人」填")
    assert "说的「我是会计」" in line and rec["answer"].endswith(focused)
    got = c.decisions(limit=200)["decisions"]
    assert got and all(d["change"] is None or d["change"] for d in got) and any(d["change"] for d in got)


def test_what_it_asked_before_is_shown_as_it_was(env, tmp_path):
    """2026-12-26 06:20 装着的那一版记下的「没动、问了你」，每一种样子各一行（tests/vectors/correct-rows.json：那一版走真的入口写的，话全是编的）：
    是不是这一条、是哪一条、是不是这几条、是不是要取消、改到哪天几点、隔了一句接着等、说了别的、又没说清、没说清是记下的哪一条。新版写给他看的，和那一版写的一个字不差。"""
    lh = Lh(env, tmp_path)
    try:
        c, was = lh.client(), json.loads((Path(__file__).parent / "vectors" / "correct-rows.json").read_text())
        assert {u.get("needs") for x in was for u in x["row"]["unclear"]} == {"是不是这一条", "是哪一条", "是不是这几条", "是不是要取消", "改到哪天几点", None}
        assert {k for x in was for u in x["row"]["unclear"] for k in ("ask", "left", "from") if k in u} == {"ask", "left", "from"} and any(x["row"].get("passed") for x in was)
        for x in was:
            conv = uid()
            ask(lh, c, "今天星期几", conv)
            lh.app.write([ledger.record("audit.correct", f"{conv}/1", {**x["row"], "conversation": conv, "turn": 1}, ledger.now_ms())], since=None)
            (got,) = [s["lines"] for s in c.turn(conv, 1)["explain"] if s["title"] == "改"]
            assert got == x["lines"]
    finally:
        lh.stop()


# ───────────── 每一种旧记录都有，每一步都走一遍 ─────────────

def of(p: dict, *keys: str) -> tuple:
    return tuple(p.get(k) for k in keys)


# 那一版的秘书会写的每一种：种类 → 从记录里看哪几样 → 要有的每一种样子
KINDS = {
    "audit.beat": None, "audit.weekly": None, "audit.remember": None, "audit.inferred": None, "audit.correct": None, "audit.memo": None, "audit.typed": None,
    "audit.asked": (lambda p: bool(p.get("error")), {True, False}), "audit.check": (lambda p: bool(p.get("error")), {True, False}),
    "audit.learn": (lambda p: bool(p.get("skipped")), {True, False}), "audit.followup": (lambda p: p.get("decision"), {"done", "sent", None}),
    "chat.conversation": None, "chat.message": None, "gateway.turn": None, "push.sent": None, "voice.memo": None,
    "chat.decision": (lambda p: p["point"], {"remind", "heard", "followup", "time", "unclear", "late", "held", "closed", "told", "remember", "name", "fill", "ask", "gemini", "cloud"}),
    "chat.consent": (lambda p: p["send"], {True, False, None}),
    "chat.proactive": (lambda p: (p["reason"], (p.get("problem") or "").split(":")[0], bool(p.get("fixed_ms"))), {
        *((r, "", False) for r in ("reminder", "followup", "heartbeat", "weekly", "learn", "name", "cloud", "memo", "made")),
        ("job_failed", "service", False), ("job_failed", "service", True), ("job_failed", "checklist", True), ("job_failed", "push", False), ("job_failed", "job", False)}),
    "chat.learn": (lambda p: of(p, "point", "status"), {
        *(("followup", s) for s in ("pending", "asked", "yes", "no", "edited")), *(("name", s) for s in ("asked", "yes", "no", "edited")),
        *(("cloud", s) for s in ("asked", "once", "always", "never")), ("time", "pending")}),
    "chat.correction": (lambda p: of(p, "action", "status"), {
        *((a, "done") for a in ("cancel", "retime", "skip", "reword", "undo", "edit", "remove", "refill")), ("cancel", "undone")}),
    "chat.habit": (lambda p: p["status"], {"active", "removed"}), "chat.fact": (lambda p: p["status"], {"active", "removed", "replaced"}),
    "chat.reminder": (lambda p: of(p, "origin", "status"), {("asked", "active"), ("asked", "done"), ("asked", "cancelled"), ("heard", "active"),
                                                            ("inferred", "active"), ("inferred", "done"), ("inferred", "cancelled")}),
}


def test_every_kind_of_row_is_in_the_recording(raw):
    had: dict[str, list[dict]] = {}
    for r in json.loads(raw)["tables"]["records"]:
        had.setdefault(r["kind"], []).append(r["payload"])
    assert KINDS.keys() <= had.keys()
    for kind, look in KINDS.items():
        if look:
            assert look[1] <= {look[0](p) for p in had[kind]}, kind


# 假模型在心跳里答什么。提示词、回答的样子改了：改这里，不改下面的步骤
ANSWERS = {LEARN: {"kind": "pattern", "about": "寄东西", "same": [], "until": None, "on": None, "but": None}, FOLLOWUP: {"done": False, "message": "钥匙配好了吗？", "alert": "钥匙"},
           CHECK: {"tell": True, "message": "大提琴修好了，可以去取了", "alert": "大提琴"}}


def errors(x, at: str = "") -> list[str]:
    """一条留底里每一处写着出错的。"""
    if isinstance(x, list):
        return [e for i, y in enumerate(x) for e in errors(y, f"{at}[{i}]")]
    if not isinstance(x, dict):
        return []
    return [e for k, v in x.items() for e in ([f"{at}.{k}：{v}"] if k in ("error", "errors", "error_code") and v else errors(v, f"{at}.{k}"))]


def went_wrong(env, after: int, caplog) -> list[str]:
    """从 after 起，说给他听的、留底里的、日志里的每一处出错。"""
    bad = [f"{r['kind']} {r['ext_id']}{e}" for r in rows(env, after) if r["kind"].startswith(("audit.", "gateway.")) for e in errors(r["payload"])]
    bad += [f"说了：{r['payload']['text']}" for r in rows(env, after) if r["kind"] == "chat.proactive"
            and ("出错" in r["payload"]["text"] or (r["payload"].get("problem") or "").startswith("job:"))]
    return bad + [f"日志：{r.getMessage()}" for r in caplog.records if r.levelno >= logging.ERROR]


def cards(env) -> list[dict]:
    """每一张“以后都这样吗”现在的样子。"""
    with env.pool.connection() as conn:
        return [r["payload"] for r in conn.execute("SELECT DISTINCT ON (ext_id) payload FROM records WHERE kind = 'chat.learn' ORDER BY ext_id, seq DESC").fetchall()]


def moment(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


@pytest.mark.weekly
@pytest.mark.parametrize("raw", [timedelta(hours=1), timedelta(hours=8, minutes=30, seconds=1)], indirect=True, ids=["saturday", "sunday"])
def test_every_step_of_the_beat_runs_on_the_old_rows(env, was, start, caplog):
    """明天一天的心跳和下星期一的那一次：到点的跟进、毛病断了和好了、清单、“以后都这样吗”（问新的、发压着的）、每周的数，每一步都真的做了，哪里都没出错。"""
    top = env.scalar("SELECT max(seq) FROM records")
    lh = start()
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'audit.told' AND seq > %s", top))
    lh.local.answers |= ANSWERS
    lh.app.hear_typed()
    env.project()
    lh.judge()
    for x in cards(env):                                # 那一版问了还没答的，答“不是”：新的一处才问得出来，问的时候这几句也给模型看
        if x["status"] == "asked" and x["point"] == "followup":
            lh.client().learn(x["learn_id"], answer="no")
    pending, = [x["learn_id"] for x in cards(env) if x["status"] == "pending"]
    day = lh.now + timedelta(days=1)
    lh.app.started = moment(day, 9)
    lh.beat(moment(day, 10))
    lh.down = {"local-helper.api"}
    for at in ((10, 30), (11, 0)):
        lh.beat(moment(day, *at))
    lh.down = set()
    lh.beat(moment(day, 11, 30))
    monday = decisions.week_start(day) + timedelta(days=7)
    for hour in (10, 11):
        lh.beat(moment(monday, hour))
    assert went_wrong(env, top, caplog) == []

    new = rows(env, top)
    beats = [r["payload"] for r in new if r["kind"] == "audit.beat"]
    assert len(beats) == 6
    done = {"跟进": sum(b["followups"]["sent"] for b in beats), "清单": sum(b["checklist"]["checked"] for b in beats), "清单说了": sum(b["checklist"]["told"] for b in beats),
            "学着问": sum(b["learn"]["asked"] for b in beats), "发压着的": sum(b["learn"]["sent"] for b in beats), "每周的数": sum(b["learn"]["weekly"] for b in beats),
            "断了": sum(len(b["health"]["told"]) for b in beats), "好了": sum(len(b["health"]["fixed"]) for b in beats)}
    assert all(b["limits"]["daily"] == 3 for b in beats)
    if day.weekday() == 0:
        # 两个周一各三条名额都已用完，不能挤掉跟进或清单。待发卡仍在，次日轮到它。
        assert all(b["left"] == 0 for b in beats) and done["发压着的"] == 0
        assert any(x["learn_id"] == pending and x["status"] == "pending" for x in cards(env))
        for hour in (10, 11):
            lh.beat(moment(monday + timedelta(days=1), hour))
        assert went_wrong(env, top, caplog) == []
        new = rows(env, top)
        more = [r["payload"] for r in new if r["kind"] == "audit.beat"][6:]
        assert [b["learn"]["sent"] for b in more] == [1, 0]
        done["发压着的"] += more[0]["learn"]["sent"]
    assert all(done.values()), done
    said = [r["payload"] for r in new if r["kind"] == "chat.proactive"]
    message, = [p for p in said if p.get("learn_id") == pending]
    card, = [x for x in cards(env) if x["learn_id"] == pending]
    assert (message["reason"], message["message_id"]) == ("learn", card["message_id"]) and card["status"] == "asked"
    assert {"followup", "heartbeat", "learn", "weekly", "job_failed"} <= {p["reason"] for p in said}
    week = [r["payload"] for r in new if r["kind"] == "audit.weekly"]
    assert any(w["mine_total"] and w["corrected"] for w in week)


def test_everything_old_opens_and_every_open_card_can_be_answered(env, was, start, caplog):
    """他能打开的每一页：每一轮的“答的过程”、每一条决定、更正。没答的卡片每一张都点得下去，旧的改动撤得回，旧的对话接得下去。"""
    top = env.scalar("SELECT max(seq) FROM records")
    lh = start()
    c = lh.client()
    items = c.sync("0")["items"]
    seen = {k: [x[k] for x in items if x["type"] == k] for k in {x["type"] for x in items}}
    with env.pool.connection() as conn:
        turns = conn.execute("SELECT conversation_id AS c, turn AS n FROM chat_turns").fetchall()
        changed = [r["payload"] for r in conn.execute("SELECT DISTINCT ON (ext_id) payload FROM records WHERE kind = 'chat.correction' ORDER BY ext_id, seq DESC").fetchall()]
    assert turns and seen and all(c.turn(t["c"], t["n"])["explain"] for t in turns if c.turn(t["c"], t["n"])["turn"]["status"] == "done")
    assert len(c.decisions(limit=200)["decisions"]) > len(was["decisions"])

    open_ = [x for x in cards(env) if x["status"] == "asked"]
    assert {x["point"] for x in open_} == {"followup", "name", "cloud"}
    for x in open_:
        got = c.learn(x["learn_id"], **({"answer": "never", "seen": x["line"]} if x["point"] == "cloud" else {"answer": "yes"}))
        assert got["status"] == ("never" if x["point"] == "cloud" else "yes")
    back = max((x for x in changed if x["action"] == "retime" and x["scope"] is None and x["status"] == "done"), key=lambda x: x["created_ms"])
    assert c.correction(back["correction_id"], status="undone")["status"] == "undone"
    lh.local.prepare, lh.cloud.answers = {"materials": [], "question": "那后来呢", "entities": []}, [["好的。"] for _ in was["conv"]]
    for conv in was["conv"].values():
        assert follow(c.send(conv, uid(), "那后来呢"))["end"]["type"] == "done"
    lh.app.sync_memory()
    lh.app.fill_memory()
    assert went_wrong(env, top, caplog) == []
