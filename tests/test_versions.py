"""旧档案与 Swift 共用的版本样本，直接验证账本。历史格式不通过 5.5 的客户端写入。"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import testdb
import zstandard
from conftest import ms

from local_helper import erase, ingest
from local_helper.blobstore import blob_key
from local_helper.ingest import ms_to_dt

V = json.loads((Path(__file__).parent / "vectors" / "versions.json").read_text())
CASES = pytest.mark.parametrize("case", V["cases"], ids=[c["name"] for c in V["cases"]])


def filled(case: dict) -> list[dict]:
    return [{**V["base"], **r} for r in case["records"]]


def note(key, text, t="2026-12-01T08:00:00", **extra):
    return {"source": "iphone:notes", "kind": "note", "ext_id": key, "t_event_ms": ms(t), "payload": {"text": text}, **extra}


def files(env):
    for sha, text in V["files"].items():
        data = text.encode()
        assert hashlib.sha256(data).hexdigest() == sha
        env.ctx.blobs.put_bytes(blob_key(sha), data)
        with env.pool.connection() as conn:
            ingest.register_blob(conn, sha, len(data), None)


def legacy(env, rows, created_ms=None):
    """用测试夹具构造历史批次，保持当时的版本和原文，不新开导入入口。"""
    head = {"local_helper_batch": 1, "created_ms": created_ms if created_ms is not None else 1_800_000_000_000, "sample": str(uuid4())}
    raw = zstandard.ZstdCompressor().compress(b"".join(ingest.canonical(r) + b"\n" for r in [head, *rows]))
    batch = ingest.parse_batch(raw, 1 << 20)
    sha, now = hashlib.sha256(raw).hexdigest(), datetime.now(timezone.utc)
    with env.pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        device = conn.execute("SELECT device_id FROM devices WHERE platform = 'macos' AND name = '测试设备'").fetchone()["device_id"]
        key = ingest._append(conn.cursor(), device, sha, len(raw), batch, batch.records, now, False)
        env.ctx.blobs.put_bytes(key, raw)
        return ingest._receipt(conn.cursor(), sha, batch, batch.records, False)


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
    assert [legacy(env, [r])["new"] == 1 for r in recs] == case["new"]
    check(env, case)
    assert [legacy(env, [r])["new"] for r in recs] == [0] * len(recs)
    assert legacy(env, recs[::-1])["new"] == 0
    check(env, case)


@CASES
def test_rules_in_one_batch(env, case):
    """同一串放在一批里，结果和一条一批一样。"""
    files(env)
    out = legacy(env, filled(case))
    assert (out["new"], out["same"]) == (sum(case["new"]), len(case["new"]) - sum(case["new"]))
    check(env, case)


def written(env, recs: list[dict]) -> list[int]:
    with env.pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        return ingest.append_records(conn, env.ctx.blobs, "dev_erase", recs, 1 << 20)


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
            legacy(env, part)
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
        assert legacy(env, said)["new"] == 0
        assert legacy(env, [{**r, "t_captured_ms": ms("2026-12-03T08:00:00")} for _, r in last.values()])["new"] == 0
        assert {i: len(versions(env, i)) for i in before} == before


def test_no_capture_time_of_its_own(env):
    """记录不带 t_captured_ms：用批次头的 created_ms（邮件、屏幕搬运器这样送）。重新分批再送，时间是新的，内容没变就不多。
    t_captured_ms 是 0 也是说了时间，不换成批次头的。"""
    def put(t, *recs):
        return legacy(env, recs, t)

    t = ms("2026-12-02T08:00:00")
    assert put(t, note("n1", "一"), note("n2", "二"))["new"] == 2
    assert put(t + 5, note("n2", "二"), note("n1", "一"))["new"] == 0
    assert put(t + 9, note("n1", "三"))["new"] == 1
    assert put(t + 20, note("n0", "很早", t_captured_ms=0))["new"] == 1
    assert versions(env, "n0")[0]["t_captured"] == datetime(1970, 1, 1, tzinfo=timezone.utc)


def test_the_seen_again_table_has_no_content(env):
    """又说一遍没变的，只留时间和是哪一版；中间的一版晚到、要补一版时，补的那版算在说没变的那一批名下（删除按批次找归档）。"""
    a = {**note("n1", "甲甲甲"), "t_captured_ms": 1000}
    legacy(env, [a])
    legacy(env, [{**a, "t_captured_ms": 3000}])
    row = env.scalar("SELECT row_to_json(s) FROM record_seen s")
    assert "甲" not in json.dumps(row, ensure_ascii=False) and row["seq"] == versions(env, "n1")[0]["seq"]
    legacy(env, [{**note("n1", "乙"), "t_captured_ms": 2000}])
    assert [r["payload"]["text"] for r in versions(env, "n1")] == ["甲甲甲", "乙", "甲甲甲"]
    assert versions(env, "n1")[0]["batch_sha256"] == row["batch_sha256"]
    assert env.scalar("SELECT count(*) FROM record_seen") == 0
    assert env.scalar("SELECT record_count FROM sources WHERE source_id = 'iphone:notes'") == 3


def test_erased_versions_do_not_count(env):
    """彻底删掉的一版不参加比对：同样的内容再来，照收（删除的窗、名单另管）。"""
    legacy(env, [{**note("n1", "甲"), "t_captured_ms": 1000}])
    legacy(env, [{**note("n1", "甲"), "t_captured_ms": 3000}])
    with env.pool.connection() as conn:
        conn.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = seq")
    assert legacy(env, [{**note("n1", "乙"), "t_captured_ms": 2000}])["new"] == 1
    assert [r["payload"]["text"] for r in versions(env, "n1")] == ["乙"]           # 说过没变的那次跟着删掉的那版一起不算
    assert legacy(env, [{**note("n1", "甲"), "t_captured_ms": 3000}])["new"] == 1


def test_erase_reaches_the_batches_that_said_no_change(env):
    """说“没变”的那几批没存新版，封存的文件里照样有那一行：彻底删除时一起去掉。"""
    when = lambda t: {**note("n1", "天王盖地虎", "2026-12-08T13:02:00"), "t_captured_ms": ms("2026-12-08T13:02:00") + t}      # noqa: E731
    legacy(env, [when(0)])
    legacy(env, [when(1000), note("n2", "别的", "2026-12-01T08:00:00")])
    legacy(env, [when(2000)])
    archived = lambda: [zstandard.ZstdDecompressor().decompressobj().decompress(f.read_bytes()).decode()      # noqa: E731
                        for f in (env.ctx.blobs.root / "inbox").rglob("*.zst")]
    assert sum("天王盖地虎" in x for x in archived()) == 3
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime(2026, 12, 8, 13, tzinfo=timezone.utc), datetime(2026, 12, 8, 14, tzinfo=timezone.utc),
                                                       source="iphone:notes"), by="测试")
    assert sum("天王盖地虎" in x for x in archived()) == 0 and sum("别的" in x for x in archived()) == 1


# ───────────── 升级 ─────────────

def test_upgrade_recomputes_every_fingerprint(env):
    """sql/024：以前的行照新算法重算指纹，和现在收件算的一样（同样的内容再送不多出版本）；彻底删掉的不动。"""
    files(env)
    recs = [{**note("a", "甲"), "tz_offset_min": 60, "t_event_end_ms": ms("2026-12-01T09:00:00.123")},
            {**note("b", "乙"), "blobs": [{"sha256": s, "role": "original", "name": n, "mime": None} for s, n in zip(V["files"], ("一.pdf", None))]},
            {**note("c", ""), "payload": {}, "gone": True}]
    legacy(env, recs)
    want = {i: versions(env, i)[0]["content_sha256"] for i in "abc"}
    with testdb.upgrading("024") as (conn, upgrade):
        conn.execute("INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_event_end, tz_offset_min, t_captured,"
                     " device_id, batch_sha256, gone, payload) OVERRIDING SYSTEM VALUE SELECT seq, source_id, kind, ext_id, 'old' || seq, t_event,"
                     " t_event_end, tz_offset_min, t_captured, device_id, batch_sha256, gone, payload FROM public.records")
        conn.execute("INSERT INTO record_blobs SELECT * FROM public.record_blobs")
        conn.execute("INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_captured, device_id, batch_sha256, gone,"
                     " payload, erased_by) OVERRIDING SYSTEM VALUE VALUES (999, 's', 'k', 'd', 'erased:999', now(), now(), 'dev', 'x', true, '{}', 1)")
        upgrade()
        got = {r["ext_id"]: r["content_sha256"] for r in conn.execute("SELECT ext_id, content_sha256 FROM upgrade.records")}
        receipt = conn.execute("SELECT receipt FROM upgrade.batches").fetchone()["receipt"]
    assert got == {**want, "d": "erased:999"}
    assert receipt == {"records": 5, "new": 3, "same": 2, "refused": 0}       # 以前没记下的回答，按登记的条数写
