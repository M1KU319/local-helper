"""总账的版本规则（docs/protocol.md 第 3 节）：来源说的最后一个状态就是当前版；重传、重扫不多出版本。
例子在 tests/vectors/versions.json，手机那头的假后台也照着它对。"""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
import zstandard
from conftest import DSN, ms, note
from psycopg.rows import dict_row
from test_secretary import Lh

from local_helper import erase
from local_helper.db import SQL_DIR
from local_helper.ingest import ms_to_dt
from local_helper.secretary import GATEWAY, SERVER, cli, ledger

V = json.loads((Path(__file__).parent / "vectors" / "versions.json").read_text())
CASES = pytest.mark.parametrize("case", V["cases"], ids=[c["name"] for c in V["cases"]])


def filled(case: dict) -> list[dict]:
    return [{**V["base"], **r} for r in case["records"]]


def files(env) -> None:
    for sha, text in V["files"].items():
        assert env.w.put_blob(text.encode()) == sha


def versions(env, ext_id: str = "E-1") -> list[dict]:
    """总账里这条记录没删的各版，当前的在最前。"""
    with env.pool.connection() as conn:
        rows = conn.execute("SELECT * FROM records WHERE ext_id = %s AND erased_by IS NULL ORDER BY t_captured DESC, seq DESC",
                            (ext_id,)).fetchall()
        for r in rows:
            r["blobs"] = conn.execute("SELECT sha256, role, name, mime FROM record_blobs WHERE record_seq = %s"
                                      " ORDER BY sha256, role, name, mime", (r["seq"],)).fetchall()
    return rows


def content(r: dict) -> tuple:
    """一条送来的记录说的内容，写成库里的样子。"""
    end = r.get("t_event_end_ms")
    return (r["payload"], r.get("gone", False), ms_to_dt(r["t_event_ms"]), None if end is None else ms_to_dt(end), r.get("tz_offset_min"),
            sorted(({"sha256": b["sha256"], "role": b.get("role", "original"), "name": b.get("name"), "mime": b.get("mime")}
                    for b in r.get("blobs", [])), key=lambda b: [str(x) for x in b.values()]))


def stored(r: dict) -> tuple:
    return (r["payload"], r["gone"], r["t_event"], r["t_event_end"], r["tz_offset_min"], sorted(r["blobs"], key=lambda b: [str(x) for x in b.values()]))


def check(env, case: dict) -> None:
    rows = versions(env)
    assert len(rows) == case["versions"]
    assert stored(rows[0]) == content(filled(case)[case["current"]])
    assert rows[0]["t_captured"] == ms_to_dt(case["current_t_captured_ms"])


@CASES
def test_rules(env, case):
    """一条一批地送；全部换一种分法再送一遍，一版都不多，当前的也不变。"""
    files(env)
    recs = filled(case)
    assert [env.w.upload([r])["new"] == 1 for r in recs] == case["new"]
    check(env, case)
    assert [env.w.upload([r])["new"] for r in recs] == [0] * len(recs)
    assert env.w.upload(recs[::-1])["new"] == 0
    check(env, case)


@CASES
def test_rules_in_one_batch(env, case):
    """同一串放在一批里，结果和一条一批一样。"""
    files(env)
    out = env.w.upload(filled(case))
    assert (out["new"], out["same"]) == (sum(case["new"]), len(case["new"]) - sum(case["new"]))
    check(env, case)


def test_rules_on_the_phone_entry(env, tmp_path):
    """8091 收的也照这套规则。"""
    files(env)
    lh = Lh(env, tmp_path)
    try:
        c = lh.client()
        for n, case in enumerate(V["cases"]):
            recs = [{**r, "ext_id": f"P-{n}"} for r in filled(case)]
            # 每批带一条不相干的：一模一样的一批会原样回第一次的回答
            assert [c.upload([r, {**r, "ext_id": f"P-{n}/{i}"}])["new"] == 2 for i, r in enumerate(recs)] == case["new"], case["name"]
            rows = versions(env, f"P-{n}")
            assert len(rows) == case["versions"] and stored(rows[0]) == content(recs[case["current"]]), case["name"]
    finally:
        lh.stop()


def written(env, recs: list[dict], device: str = SERVER) -> list[int]:
    with env.pool.connection() as conn:
        return ledger.append(conn, env.ctx.blobs, device, recs, 1 << 20)


@pytest.mark.parametrize("case", V["mac"]["cases"], ids=[c["name"] for c in V["mac"]["cases"]])
def test_what_this_mac_writes_last_is_current(env, case):
    """Mac 自己写的：钟往回拨过，写在后面的照样是当前版；按采集时间认的（Mac 上）和按编号认的（App）是同一版。"""
    recs = [{**V["mac"]["base"], **r} for r in case["records"]]
    seqs = [written(env, [r])[0] for r in recs]
    rows = versions(env, "R-1")
    assert [i == 0 or s not in seqs[:i] for i, s in enumerate(seqs)] == case["new"]
    assert len(rows) == case["versions"] and rows[0]["payload"] == recs[case["current"]]["payload"]
    assert rows[0]["t_captured"] == ms_to_dt(case["current_t_captured_ms"])
    assert rows[0]["seq"] == max(r["seq"] for r in rows) == seqs[-1]


def test_the_clock_goes_back_in_one_batch_and_in_the_gateway(env):
    """一批里同一条写两次；网关写的一轮：也是写在后面的算。"""
    r = {**V["mac"]["base"], **V["mac"]["cases"][1]["records"][0]}
    a, b = written(env, [r, {**r, "t_captured_ms": 5, "payload": {"status": "done"}}])
    assert versions(env, "R-1")[0]["seq"] == b > a
    turn = {**r, "source": "mac:gateway", "kind": "gateway.turn", "ext_id": "c1/1"}
    written(env, [turn], GATEWAY)
    written(env, [{**turn, "t_captured_ms": 7, "payload": {"status": "failed"}}], GATEWAY)
    assert versions(env, "c1/1")[0]["payload"] == {"status": "failed"}


def test_done_counts_after_the_clock_goes_back(env, tmp_path, monkeypatch):
    """钟快两分钟时提醒响了，对时拨回来，他点完成：Mac 上也是完成，不会再响。"""
    real, off = ledger.now_ms, [0]
    monkeypatch.setattr(ledger, "now_ms", lambda: real() + off[0])
    lh = Lh(env, tmp_path)
    try:
        c = lh.client()
        off[0] = 120_000
        rid = cli.remind(env.pool, lh.settings, "编的", within="1h")["reminder_id"]
        off[0] = 0
        assert c.reminder(rid, status="done")["reminder"]["status"] == "done"
        assert env.scalar("SELECT status FROM chat_reminders WHERE reminder_id = %s", rid) == "done"
        last = [i["reminder"]["status"] for i in c.sync("0")["items"] if i["type"] == "reminder"][-1]
        assert last == versions(env, rid)[0]["payload"]["status"] == "done"
    finally:
        lh.stop()


def test_random_order_grouping_and_retries(env):
    """随机的来源：几条记录各自改来改去，乱序、乱分批、夹着重传。不管怎么到，当前版 = 来源采集时间最晚的那一次说的
    （同一刻说了两样的，后到的算）；全部重传、换个时间重扫，都不多出版本。"""
    rng = random.Random(7)
    say = [{"payload": {"text": x}} for x in "甲乙丙"] + [{"payload": {}, "gone": True}, {"payload": {"text": "甲"}, "tz_offset_min": 60}]
    for turn in range(12):
        ids = [f"r{turn}-{i}" for i in range(3)]
        said = [{**note(i, ""), "t_captured_ms": ms("2026-12-02T08:00:00") + rng.randrange(8) * 1000, **rng.choice(say)}
                for i in ids for _ in range(rng.randrange(1, 9))]
        rng.shuffle(said)
        last: dict[str, tuple] = {}
        seen: dict[tuple, int] = {}
        left = said[:]
        n = 0
        while left:
            k = rng.randrange(1, 5)
            part, left = left[:k], left[k:]
            part += rng.sample(said[:n], min(n, rng.randrange(3)))       # 夹着重传
            n += k
            env.w.upload(part)
        for at, r in enumerate(said):
            key = (r["ext_id"], r["t_captured_ms"], json.dumps(content(r), default=str))
            seen.setdefault(key, at)                                     # 重传不算又说了一次
            order = (r["t_captured_ms"], seen[key])
            if r["ext_id"] not in last or order > last[r["ext_id"]][0]:
                last[r["ext_id"]] = (order, r)
        before = {i: len(versions(env, i)) for i in ids if i in last}
        for i, (_, r) in last.items():
            assert stored(versions(env, i)[0]) == content(r)
        rng.shuffle(said)
        assert env.w.upload(said)["new"] == 0
        assert env.w.upload([{**r, "t_captured_ms": ms("2026-12-03T08:00:00")} for _, r in last.values()])["new"] == 0
        assert {i: len(versions(env, i)) for i in before} == before


def test_no_capture_time_of_its_own(env):
    """记录不带 t_captured_ms：用批次头的 created_ms（邮件、屏幕搬运器这样送）。重新分批再送，时间是新的，内容没变就不多。
    t_captured_ms 是 0 也是说了时间，不换成批次头的。"""
    head = lambda t: json.dumps({"local_helper_batch": 1, "created_ms": t})      # noqa: E731
    put = lambda t, *recs: env.w.put_batch("\n".join([head(t), *map(json.dumps, recs)]).encode())      # noqa: E731
    t = ms("2026-12-02T08:00:00")
    assert put(t, note("n1", "一"), note("n2", "二"))["new"] == 2
    assert put(t + 5, note("n2", "二"), note("n1", "一"))["new"] == 0
    assert put(t + 9, note("n1", "三"))["new"] == 1
    assert put(t + 20, note("n0", "很早", t_captured_ms=0))["new"] == 1
    assert versions(env, "n0")[0]["t_captured"] == datetime(1970, 1, 1, tzinfo=timezone.utc)


def test_the_seen_again_table_has_no_content(env):
    """又说一遍没变的，只留时间和是哪一版；中间的一版晚到、要补一版时，补的那版算在说没变的那一批名下（删除按批次找归档）。"""
    a = {**note("n1", "甲甲甲"), "t_captured_ms": 1000}
    env.w.upload([a])
    env.w.upload([{**a, "t_captured_ms": 3000}])
    row = env.scalar("SELECT row_to_json(s) FROM record_seen s")
    assert "甲" not in json.dumps(row, ensure_ascii=False) and row["seq"] == versions(env, "n1")[0]["seq"]
    env.w.upload([{**note("n1", "乙"), "t_captured_ms": 2000}])
    assert [r["payload"]["text"] for r in versions(env, "n1")] == ["甲甲甲", "乙", "甲甲甲"]
    assert versions(env, "n1")[0]["batch_sha256"] == row["batch_sha256"]
    assert env.scalar("SELECT count(*) FROM record_seen") == 0
    assert env.scalar("SELECT record_count FROM sources WHERE source_id = 'iphone:notes'") == 3


def test_erased_versions_do_not_count(env):
    """彻底删掉的一版不参加比对：同样的内容再来，照收（删除的窗、名单另管）。"""
    env.w.upload([{**note("n1", "甲"), "t_captured_ms": 1000}])
    env.w.upload([{**note("n1", "甲"), "t_captured_ms": 3000}])
    with env.pool.connection() as conn:
        conn.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = seq")
    assert env.w.upload([{**note("n1", "乙"), "t_captured_ms": 2000}])["new"] == 1
    assert [r["payload"]["text"] for r in versions(env, "n1")] == ["乙"]           # 说过没变的那次跟着删掉的那版一起不算
    assert env.w.upload([{**note("n1", "甲"), "t_captured_ms": 3000}])["new"] == 1


def test_erase_reaches_the_batches_that_said_no_change(env):
    """说“没变”的那几批没存新版，封存的文件里照样有那一行：彻底删除时一起去掉。"""
    when = lambda t: {**note("n1", "天王盖地虎", "2026-12-08T13:02:00"), "t_captured_ms": ms("2026-12-08T13:02:00") + t}      # noqa: E731
    env.w.upload([when(0)])
    env.w.upload([when(1000), note("n2", "别的", "2026-12-01T08:00:00")])
    env.w.upload([when(2000)])
    archived = lambda: [zstandard.ZstdDecompressor().decompressobj().decompress(f.read_bytes()).decode()      # noqa: E731
                        for f in (env.ctx.blobs.root / "inbox").rglob("*.zst")]
    assert sum("天王盖地虎" in x for x in archived()) == 3
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime(2026, 12, 8, 13, tzinfo=timezone.utc), datetime(2026, 12, 8, 14, tzinfo=timezone.utc),
                                                       source="iphone:notes"), by="测试", screenpipe=None)
    assert sum("天王盖地虎" in x for x in archived()) == 0 and sum("别的" in x for x in archived()) == 1


# ───────────── 升级 ─────────────

def test_upgrade_recomputes_every_fingerprint(env):
    """sql/024：以前的行照新算法重算指纹，和现在收件算的一样（同样的内容再送不多出版本）；彻底删掉的不动。
    在一个事务里、另一个 schema 里从 001 跑起，最后回滚。"""
    files(env)
    recs = [{**note("a", "甲"), "tz_offset_min": 60, "t_event_end_ms": ms("2026-12-01T09:00:00.123")},
            {**note("b", "乙"), "blobs": [{"sha256": s, "role": "original", "name": n, "mime": None} for s, n in zip(V["files"], ("一.pdf", None))]},
            {**note("c", ""), "payload": {}, "gone": True}]
    env.w.upload(recs)
    want = {i: versions(env, i)[0]["content_sha256"] for i in "abc"}
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        conn.execute("CREATE SCHEMA upgrade")
        conn.execute("SET LOCAL search_path = upgrade, public")
        paths = sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))
        for p in paths:
            if p.name < "024":
                conn.execute(p.read_text())
        conn.execute("INSERT INTO blobs (sha256, byte_size) SELECT sha256, byte_size FROM public.blobs")
        conn.execute("INSERT INTO devices SELECT * FROM public.devices WHERE device_id NOT IN (SELECT device_id FROM devices)")
        conn.execute("INSERT INTO batches (batch_sha256, device_id, record_count, new_records, byte_size, object_key)"
                     " SELECT 'x', device_id, 5, 3, 1, 'inbox/x' FROM devices LIMIT 1")
        conn.execute("INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_event_end, tz_offset_min, t_captured,"
                     " device_id, batch_sha256, gone, payload) OVERRIDING SYSTEM VALUE SELECT seq, source_id, kind, ext_id, 'old' || seq, t_event,"
                     " t_event_end, tz_offset_min, t_captured, device_id, batch_sha256, gone, payload FROM public.records")
        conn.execute("INSERT INTO record_blobs SELECT * FROM public.record_blobs")
        conn.execute("INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_captured, device_id, batch_sha256, gone,"
                     " payload, erased_by) OVERRIDING SYSTEM VALUE VALUES (999, 's', 'k', 'd', 'erased:999', now(), now(), 'dev', 'x', true, '{}', 1)")
        for p in paths:
            if p.name >= "024":
                conn.execute(p.read_text())
        got = {r["ext_id"]: r["content_sha256"] for r in conn.execute("SELECT ext_id, content_sha256 FROM upgrade.records")}
        receipt = conn.execute("SELECT receipt FROM upgrade.batches").fetchone()["receipt"]
        conn.rollback()
    assert got == {**want, "d": "erased:999"}
    assert receipt == {"records": 5, "new": 3, "same": 2, "refused": 0, "bad": []}       # 以前没记下的回答，按登记的条数写
