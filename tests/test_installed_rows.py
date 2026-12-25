"""装新版的那一刻：库是 2026-12-25 装着的那一版留下的（tests/vectors/installed-before.json：那一版走真的入口、真的后台、真的关卡写的，话全是编的），
新版起来以后，他以前定的、说过的、记下的，一样不变；不推一遍旧消息，不拿旧的再问模型，索引不重算。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from test_secretary import Lh
from test_secretary_why import ask

from local_helper.projections import request_replay
from local_helper.secretary import consent, ledger

DAY = 86_400_000
RAW = (Path(__file__).parent / "vectors" / "installed-before.json").read_text()


def today(raw: str) -> dict:
    """整天整天地挪到此刻以前（不到一天），时间照旧。"""
    on = -(-(ledger.now_ms() - json.loads(raw)["now_ms"]) // DAY) * DAY - DAY
    raw = re.sub(r"(?<![\w-])1[78]\d{11}(?!\d)", lambda m: str(int(m[0]) + on), raw)
    return json.loads(re.sub(r"\b20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:[+-]\d\d:\d\d)?", lambda m: (datetime.fromisoformat(m[0]) + timedelta(milliseconds=on)).isoformat(), raw))


FIRST = ("devices", "sources", "batches", "records")          # 别的表指着它们


@pytest.fixture()
def was(env, tmp_path) -> dict:
    """库是那一版留下的样子，新版还没起来。向量没留，填一个假的。"""
    was = today(RAW)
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

    # 写进总账的只有两样：以前的每一轮都算告诉过了；清单上以前认过的几行，答案照旧，去掉了的那一行也在
    new = rows(env, top)
    assert [r["kind"] for r in new].count("audit.told") == index["chat_turns"] + 1 and {r["kind"] for r in new} == {"audit.told", "audit.typed"}
    lines = {r["payload"]["line"]: (r["payload"]["stay"], r["payload"]["gone"]) for r in new if r["kind"] == "audit.typed"}
    assert lines == {"大提琴修好了没有": (False, False), "合同签了没有，这件事别告诉别人": (True, False), "体检报告出了没有，这件事别告诉别人": (True, True)}
    # 不推，不说，不拿旧的问模型，云端一次都没叫
    assert not lh.apns.got and not lh.local.prompts and not lh.cloud.calls

    # 授权、他说过别往外说的在哪儿、记着的
    with env.pool.connection() as conn:
        assert {k: {x: v[x] for x in ("send", "seq", "changed_ms")} for k, v in consent.now(conn).items()} == was["grants"]
        assert set(consent.ever(conn, "").split("、")) == set(was["ever"].split("、"))
        assert {x.line for x in consent.secrets(conn) if x.kind == "checklist"} == {"合同签了没有，这件事别告诉别人", "体检报告出了没有，这件事别告诉别人"}
        old = next(r["payload"] for r in rows(env) if r["kind"] == "chat.proactive" and r["payload"].get("check_id"))
        assert old["seen"]["checks"] and consent.UNCLEAR not in consent.unpack(old["seen"])          # 看清单说的一句，认得出是照哪一行说的
        assert consent.pack(consent.unpack(old["seen"])) == old["seen"]                               # 写出去也是那个样子：退回那一版，它读得懂
    c = lh.client()
    assert {m["id"]: m["line"] for m in c.memory()} == was["memory"]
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
    """版本不升，得是一样的总账投出来一样的字：从头重算一遍，和那一版算的一条一条对。"""
    def docs() -> list:
        with env.pool.connection() as conn:
            return conn.execute("SELECT to_jsonb(d) - 'doc_id' - 'id' AS d FROM search_docs d ORDER BY d.kind, d.ext_id, to_jsonb(d)::text").fetchall()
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


def test_what_it_decided_before_can_be_explained(env, was, start):
    """那一版写下的决定，问为什么，说的就是那时写下的依据；没写过依据的（命令行建的提醒），说没有留下。App 里每一条都带着怎样能改，或者没有这一句。"""
    lh = start()
    c, old = lh.client(), {r["seq"]: r["payload"] for r in was["tables"]["records"] if r["kind"] == "chat.decision"}
    texts = {r["payload"]["reminder_id"]: r["payload"]["text"] for r in was["tables"]["records"] if r["kind"] == "chat.reminder"}
    for rid, text in texts.items():
        whys = [old[k]["why"] for k in sorted(old) if old[k]["reminder_id"] == rid]
        lines, rec = ask(lh, c, f"{text}那条你为什么这样定")
        if whys:
            (line,) = [x for x in lines if x.startswith(f"提醒「{text}」。")]
            at = [line.index(f"（当时的依据：{w}）") for w in whys]
            assert at == sorted(at) and rec["stay"] == "why"
            assert ("你改了：取消了" in line and "现在：取消了" in line) == (text == "洗车")
        else:
            assert text == "关火" and lines == ["关于「关火」没有留下为什么的记录"]
    for question, words in (("你为什么记着我妈妈叫陈桂芳", ["那句话里告诉我的"]), ("你为什么告诉我大提琴修好了没有", ["从你的资料里找到的："]),
                            ("帮我填签证那次，你职业那一格为什么这样填", ["你 20:16 说的「我是会计」", "你改了："])):
        lines, _ = ask(lh, c, question)
        assert all(any(w in x for x in lines) for w in words), (question, lines)
    got = c.decisions(limit=200)["decisions"]
    assert got and all(d["change"] is None or d["change"] for d in got) and any(d["change"] for d in got)
