"""5.5 合成验收。真实 ASGI 收件和隔离 PostgreSQL，不连接设备或外部服务。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from late import everywhere
from local_helper import auth, authorization as az, capture, erase, ingest
from local_helper.blobstore import blob_key
from local_helper.client import Client, UploadError
from local_helper.secretary import pairing, server
from paired_client import ApiError, Client as App, OuterError
from test_capture import T, but, correction, gap, interval, note, retired, uid, visit, voice


def at(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def desktop(env, platform):
    with env.pool.connection() as conn:
        device = auth.create_device(conn, "合成设备", platform)
        token = auth.create_token(conn, device, ["write"])
    return Client(token=token, http=env.http)


@pytest.fixture
def paired(env):
    """只走内存里的 ASGI。测试密钥和临时 socket 都在测试目录，绝不使用用户的 App 目录。"""
    settings = replace(env.http.app.state.settings, secretary_local_url="http://testserver/lh",
                       pair_socket=str(env.ctx.blobs.root.parent / "pair" / "p"))
    app = server.Entrance(settings, blobs=env.ctx.blobs, die=lambda: pytest.fail("入口后台任务退出"))
    with TestClient(app) as http:
        def new(platform="ios"):
            line = pairing.invite(env.pool, settings, app.keys)
            client = App.from_invite(line, http=http, platform=platform)
            client.pair("合成设备")
            return client
        yield new


def rows(env, **params):
    return env.r.get("/v1/records", **params)["records"]


def wipe(env, source, start=T, end=T + 1):
    settings = env.http.app.state.settings
    report = erase.execute(env.pool, env.ctx.blobs, erase.Scope(at(start), at(end), source=source),
                           by="合成验收", diary=Path(settings.diary_dir), errands=Path(settings.errand_dir))
    assert report["seq"] and not report["errors"]
    return report


def allowed(env, source, activity, effect, party=az.HERE):
    with env.pool.connection() as conn:
        az.decide(conn, source, activity, party, effect)


def synthetic_aac(frames=8):
    # 16 字节的合成 ADTS 帧。只验证分块、字节和引用，不主张音质或可播放性。
    return (bytes.fromhex("ff f9 50 40 02 1f fc") + bytes(9)) * frames


def stored_audio(phone, n=1, data=synthetic_aac(), **extra):
    r = voice(n, **extra)
    r["blobs"][0]["sha256"] = phone.put_file(data)
    return r


def test_all_pairs_half_year_and_provenance(env, paired):
    phone = paired()
    win = desktop(env, "windows")
    text = "同名的人 张三\nCafe\u0301 与 张三 🍎"
    local = [interval(), gap(2, source="mac:activity"), note(3, text, ref="照片-本机-甲"), correction(4, 3)]
    distant = 183 * 86400000
    pc = [interval(5, source="windows:activity"), gap(6, reason="restart")]
    device = [visit(), stored_audio(phone), note(7, text, source="iphone:manual"), correction(8, 7, source="iphone:manual")]
    assert env.w.upload(local)["new"] == 4
    assert win.upload(pc)["new"] == 2
    assert phone.upload(device)["new"] == 4
    assert env.w.upload([{**note(9, "半年后"), "t_event_ms": T + distant, "t_captured_ms": T + distant}])["new"] == 1
    early = rows(env, **{"from": at(T).isoformat(), "to": at(T + distant).isoformat()})
    assert len(early) == len(capture.PAIRS) == 10
    assert {(r["source"], r["kind"]) for r in early} == set(capture.PAIRS)
    records = {(r["source"], r["ext_id"]): r for r in early}
    assert len({r["device_id"] for r in early}) == 3
    for incoming in local + pc + device:
        expected = records[incoming["source"], incoming["ext_id"]]
        detail = env.r.get(f"/v1/records/{expected['seq']}")
        assert detail["payload"] == incoming["payload"] == expected["payload"]
        assert detail["tz_offset_min"] == incoming.get("tz_offset_min")
        assert datetime.fromisoformat(detail["t_event"]) == at(incoming["t_event_ms"])
        assert detail["is_current"] and len(detail["versions"]) == 1
        if incoming in device:
            assert detail["device_id"] == phone.device_id
    assert {r["ext_id"] for r in rows(env, q="张三")} == {uid(3), uid(7)}
    assert rows(env, source="mac:manual", ext_id=uid(3))[0]["payload"] == local[2]["payload"]
    assert {r["ext_id"] for r in rows(env, **{"from": at(T + distant).isoformat()})} == {uid(9)}
    assert [r["ext_id"] for r in rows(env, kind="owner.note", limit=1, offset=1, order="asc")] == [uid(7)]


def test_immutable_claims_cross_device_and_replay(env):
    original = note(1, "本人原话")
    writer = desktop(env, "macos")
    assert env.w.upload([original, correction()])["new"] == 2
    assert env.w.upload([original, correction()], compress=False)["same"] == 2
    other = note(99, "同批的不要先落账")
    for who, bad in ((writer, original), (writer, correction(3)), (env.w, note(1, "同编号改原文")),
                     (env.w, correction(2, text="同编号改更正")), (env.w, correction(3, 2))):
        with pytest.raises(UploadError) as e:
            who.upload([other, bad])
        assert e.value.status == 422 and e.value.body["bad"][0]["line"] == 3
    assert not rows(env, ext_id=uid(99))
    assert rows(env, ext_id=uid(1))[0]["payload"] == original["payload"]
    assert env.w.upload([correction(3, text="再改一次")])["new"] == 1
    assert {r["ext_id"] for r in rows(env, kind="owner.correction")} == {uid(2), uid(3)}


def dated(client, created, *records):
    """一批桌面记录，批次头写指定的创建时刻。返回（回执，实际发送的字节）。"""
    raw = b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in ({"local_helper_batch": 1, "created_ms": created}, *records))
    return client.put_batch(raw, compress=False), raw


def counts(receipt):
    return tuple(receipt[k] for k in ("records", "new", "same", "refused"))


def test_delayed_older_batch_repeats_are_not_new_versions(env):
    """没写 t_captured_ms 的原话和更正，按批次头定时刻。更早的一批晚到，带着同样两条和一条新的：只有新的入账。"""
    said, fixed = "delayed-original-55137", "delayed-correction-55137"
    first, fix, other = (but(r, "t_captured_ms", ...) for r in (note(1, said), correction(2, text=fixed), note(3, "不相干")))
    fix["t_event_ms"], other["t_event_ms"] = T + 10, T + 20
    sent = [dated(env.w, T + 2000, first, fix), dated(env.w, T + 1000, fix, first, other)]
    assert [counts(out) for out, _ in sent] == [(2, 2, 0, 0), (3, 1, 2, 0)]
    seqs = {r["ext_id"]: r["seq"] for r in rows(env)}
    stored = {ingest.sha256_hex(raw): raw for _, raw in sent}

    def unchanged():
        detail = env.r.get(f"/v1/records/{seqs[uid(1)]}")
        assert detail["corrections"] == [seqs[uid(2)]] and detail["effective_seq"] == seqs[uid(2)]
        for n in (1, 2):      # 第一次收下的那一版原样留着
            r = env.r.get(f"/v1/records/{seqs[uid(n)]}")
            assert len(r["versions"]) == 1 and r["is_current"]
            assert datetime.fromisoformat(r["t_captured"]) == at(T + 2000) and r["batch_sha256"] == ingest.sha256_hex(sent[0][1])
        assert env.scalar("SELECT count(*) FROM records") == env.scalar("SELECT record_count FROM sources WHERE source_id = 'mac:manual'") == 3

    unchanged()
    # 早说的那次有据可查，批次原样封存
    assert env.scalar("SELECT array_agg(seq ORDER BY seq) FROM record_seen WHERE batch_sha256 = %s AND t_captured = %s",
                      ingest.sha256_hex(sent[1][1]), at(T + 1000)) == sorted([seqs[uid(1)], seqs[uid(2)]])
    with env.pool.connection() as conn:
        sealed = {b["batch_sha256"]: env.ctx.blobs.get_bytes(b["object_key"]) for b in conn.execute("SELECT batch_sha256, object_key FROM batches")}
    assert sealed == stored
    for out, raw in sent:      # 整批重送：第一次的回执
        again = env.w.put_batch(raw, compress=False)
        assert again["status"] == "duplicate" and counts(again) == counts(out)
    for created in (T + 1500, T + 500, T + 3000):
        assert counts(dated(env.w, created, first, fix)[0]) == (2, 0, 2, 0)
    unchanged()
    with pytest.raises(UploadError) as e:
        dated(env.w, T + 400, other, but(first, "payload.text", "改了"))
    assert e.value.status == 422
    with pytest.raises(UploadError) as e:
        dated(desktop(env, "macos"), T + 300, first)
    assert e.value.status == 422
    unchanged()
    wipe(env, "mac:manual")
    assert not everywhere(env, [said, fixed], env.ctx.blobs.root)
    assert counts(dated(env.w, T + 200, fix, first, other)[0]) == (3, 0, 1, 2)
    assert [r["ext_id"] for r in rows(env, source="mac:manual")] == [uid(3)]
    assert not everywhere(env, [said, fixed], env.ctx.blobs.root)


@pytest.mark.parametrize("together", [False, True], ids=["分批", "同批"])
def test_earlier_readings_keep_one_version_of_every_immutable_pair(env, paired, together):
    """写明了更早的 t_captured_ms 也一样，分几批、在一批里都只存一版。"""
    phone, pairs = paired(), set()
    for who, records in ((env.w, [interval(), gap(2, source="mac:activity"), note(3), correction(4, 3)]),
                         (desktop(env, "windows"), [interval(5, source="windows:activity"), gap(6)]),
                         (phone, [stored_audio(phone, 7), note(8, source="iphone:manual"), correction(9, 8, source="iphone:manual")])):
        pairs |= {(r["source"], r["kind"]) for r in records}
        readings = [[{**r, "t_captured_ms": T + t} for r in records] for t in (9000, 3000, 6000, 1000)]
        n = len(records)
        if together:
            assert counts(who.upload(sum(readings, []))) == (4 * n, n, 3 * n, 0)
        else:
            assert [counts(who.upload(x)) for x in readings] == [(n, n, 0, 0)] + [(n, 0, n, 0)] * 3
    assert pairs == {p for p in capture.PAIRS if p[1] != capture.VISIT}
    assert env.scalar("SELECT count(*) FROM records") == len(pairs)
    assert env.scalar("SELECT count(*) FROM records WHERE t_captured = %s", at(T + 9000)) == len(pairs)
    assert env.scalar("SELECT count(*) FROM record_seen") == 3 * len(pairs)


def test_repeats_do_not_reorder_corrections_of_the_same_moment(env):
    """两条更正写着同一发生时刻，先后看采集时间。哪一条再说一遍，早说晚说，都不换位置。"""
    first, second = ({**correction(n, text=f"第 {n} 条"), "t_captured_ms": T + 1000 * n} for n in (2, 3))
    env.w.upload([note(), first, second])
    seqs = {r["ext_id"]: r["seq"] for r in rows(env)}
    order = [seqs[uid(2)], seqs[uid(3)]]
    for r, t in ((first, 9000), (second, 500), (first, 400), (second, 9500), (first, 9900)):
        assert counts(env.w.upload([{**r, "t_captured_ms": T + t}])) == (1, 0, 1, 0)
        detail = env.r.get(f"/v1/records/{seqs[uid(1)]}")
        assert detail["corrections"] == order and detail["effective_seq"] == order[-1]


def test_earlier_voice_reading_then_marker_and_erasure(env, paired):
    """录音较早的一次读到晚来，仍是一版。撤回以后两次原样重传都照收、都不露面，更早的新说法不收。彻底删除后全都拒收。"""
    phone = paired()
    late = stored_audio(phone)
    early = {**late, "t_captured_ms": T + 3000}
    assert [counts(phone.upload([r])) for r in (late, early)] == [(1, 1, 0, 0), (1, 0, 1, 0)]
    assert len(env.r.get(f"/v1/records/{rows(env)[0]['seq']}")["versions"]) == 1
    assert phone.upload([retired()])["new"] == 1
    assert counts(phone.upload([early, late])) == (2, 0, 2, 0)
    with pytest.raises(ApiError) as e:
        phone.upload([{**late, "t_captured_ms": T + 2999}])
    assert e.value.status == 422
    assert not rows(env) and env.scalar("SELECT count(*) FROM records") == 2
    wipe(env, "iphone:voice")
    assert counts(phone.upload([late, early])) == (2, 0, 0, 2)
    assert not env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND kind = 'voice.memo'")


def test_visits_still_keep_every_version(env, paired):
    """对照：到访会补全。更早说过的一次晚到，照旧另成一版，中间的变化不丢。旧种类的见 test_versions.py。"""
    phone = paired()
    stay = [visit(t_captured_ms=T + 900), visit(t_captured_ms=T + 300), visit(left=T + 120, t_captured_ms=T + 600)]
    assert [phone.upload([r])["new"] for r in stay] == [1, 1, 1]
    current, = rows(env, kind="location.visit")
    assert "departure_ms" not in current["payload"]
    assert len(env.r.get(f"/v1/records/{current['seq']}")["versions"]) == 3


def test_mixed_batch_does_not_leak_or_seal_rejected_data(env, caplog):
    marker = "forbid-on-disk-71037"
    bad = [{**note(5), marker: 1}, note(6, **{marker: "something"}), {**note(7), "source": marker},
           {**note(8), "kind": marker}, {**interval(), "payload": {"app": "app", "url": marker}},
           {**note(9), "blobs": [{"name": marker, "sha256": "ab" * 32}]}]
    for item in bad:
        with pytest.raises(UploadError) as exc:
            env.w.upload([note(1, marker), item])
        assert exc.value.status == 422 and marker not in str(exc.value)
    first = b'{"local_helper_batch":1,"created_ms":0}'
    raw = json.dumps(note(10, marker)).encode()
    for header, line in ((first[:-1] + b',"created_ms":1}', raw), (first, b'{"private":"x","private":2,' + raw[1:]),
                         (first, b'{"source":"old",' + raw[1:]), (first[:-1] + b',"cursor":{}}', raw)):
        with pytest.raises(UploadError) as exc:
            env.w.put_batch(header + b"\n" + line + b"\n")
        assert exc.value.status == 422 and marker not in str(exc.value)
    assert marker not in caplog.text
    assert not everywhere(env, [marker], env.ctx.blobs.root)
    assert not env.scalar("SELECT count(*) FROM batches")


def test_cascade_late_replay_and_independent_namesake(env):
    first, fixed = "privateoriginal817754", "privatefix527315"
    note1 = note(1, first)
    later = {**correction(2, text=fixed), "t_event_ms": T + 10000}
    unrelated = {**note(3, "同名的另一人"), "t_event_ms": T + 10000}
    original = [note1, later, unrelated]
    env.w.upload(original)
    old_seq = rows(env, ext_id=uid(2))[0]["seq"]
    assert everywhere(env, [fixed], env.ctx.blobs.root)
    wipe(env, "mac:manual")
    assert not everywhere(env, [first, fixed], env.ctx.blobs.root)
    assert env.http.get(f"/v1/records/{old_seq}", headers=env.r.headers).status_code == 404
    env.w.upload([later, {**unrelated, "ext_id": uid(4)}], compress=False)
    env.w.upload(original, compress=False)
    assert {r["ext_id"] for r in rows(env, source="mac:manual")} == {uid(3), uid(4)}
    assert not everywhere(env, [first, fixed], env.ctx.blobs.root)


def test_preview_and_late_correction_after_confirmed_erasure(env):
    original = note(1, "not-in-preview-82378")
    later = [{**correction(n), "t_event_ms": T + n} for n in (2, 3)]
    other = {**note(4, "不相干"), "t_event_ms": T + 8}
    env.w.upload([original, *later, other])
    args = SimpleNamespace(what="range", source="mac:manual", app=None, turns=False, execute=False,
                           t_from=at(T).isoformat(), t_to=at(T + 1).isoformat())
    report = erase.cli(args, env.http.app.state.settings, env.pool)
    preview = erase.text(report)
    assert "not-in-preview-82378" not in preview and "改成这样" not in preview
    assert len(report["manual"]) == 3
    for r in rows(env):
        assert (f"{r['kind']}  seq={r['seq']}" in preview) == (r["ext_id"] != uid(4))
    wipe(env, "mac:manual")
    late = {**correction(5, text="not-in-archive-29844"), "t_event_ms": T + 20}
    with pytest.raises(UploadError) as err:
        desktop(env, "macos").upload([late])
    assert err.value.status == 422
    out = env.w.upload([original, late, {**other, "ext_id": uid(6)}])
    assert (out["refused"], out["new"]) == (2, 1)
    assert {r["ext_id"] for r in rows(env, source="mac:manual")} == {uid(4), uid(6)}
    assert not everywhere(env, ["not-in-preview-82378", "not-in-archive-29844"], env.ctx.blobs.root)


def test_late_initial_note_and_its_out_of_window_correction(env):
    wipe(env, "mac:manual")
    secret = "delayed-and-erased-817753"
    env.w.upload([note(1, secret), {**correction(2, text=secret), "t_event_ms": T + 8},
                  {**note(3, "独立"), "t_event_ms": T + 9}])
    assert [r["ext_id"] for r in rows(env, source="mac:manual")] == [uid(3)]
    assert not everywhere(env, [secret], env.ctx.blobs.root)


def test_visits_cannot_be_reopened_by_late_arrival(env, paired):
    app = paired()
    app.upload([visit(left=T + 120, t_captured_ms=T + 121)])
    app.upload([visit()])
    current, = rows(env, kind="location.visit")
    assert current["payload"]["departure_ms"] == T + 120
    assert not rows(env, kind="location.visit", **{"from": at(T + 120).isoformat()})
    assert rows(env, kind="location.visit", **{"from": at(T + 119).isoformat()})
    wipe(env, "iphone:location", T + 5, T + 8)
    assert not rows(env, kind="location.visit")
    app.upload([visit(t_captured_ms=T + 130)])
    assert not rows(env, kind="location.visit")


def test_voice_resume_raw_bytes_identity_retirement_and_purge(env, paired):
    phone, other = paired(), paired()
    original = synthetic_aac(512)
    sha = hashlib.sha256(original).hexdigest()
    assert phone.put_chunk(sha, 0, len(original), original[:400])["received"] == 400
    assert phone.held([sha])["partial"] == {sha: 400}
    assert not other.held([sha])["partial"]
    item = stored_audio(phone, data=original, duration_s=60)
    assert item["blobs"][0]["sha256"] == sha
    assert phone.upload([item])["new"] == 1
    seq = rows(env, kind="voice.memo")[0]["seq"]
    info = env.r.get(f"/v1/records/{seq}")["blobs"]
    assert info == [{**item["blobs"][0], "byte_size": len(original)}]
    path = f"/v1/blobs/sha256:{sha}"
    assert env.http.get(path, headers=env.r.headers).content == original
    assert env.http.get(path, headers=env.w.headers).status_code == 403
    # JSON 数值不能绕开记录的内容指纹。
    with pytest.raises(ApiError) as e:
        phone.upload([{**item, "payload": {"duration_s": 60.0, "stop": "user"}}])
    assert e.value.status == 422
    assert other.held([sha])["held"] == []
    with pytest.raises(ApiError) as e:
        other.upload([{**item, "ext_id": uid(9), "blobs": [{**info[0], "name": uid(9) + ".aac", "byte_size": None}]}])
    assert e.value.status == 422
    alias = voice(9)
    alias["blobs"][0]["sha256"] = sha
    with pytest.raises(ApiError) as e:
        other.upload([alias])
    assert e.value.status == 409 and e.value.body["missing"] == [sha]
    for caller, marker in [(other, retired()), (phone, retired(start=T - 1)), (phone, retired(at=T + 100))]:
        with pytest.raises(ApiError) as e:
            caller.upload([marker])
        assert e.value.status == 422
    assert phone.upload([retired()])["new"] == 1
    assert not rows(env, kind="voice.memo")
    assert env.http.get(path, headers=env.r.headers).status_code == 404
    assert env.http.get(f"/v1/records/{seq}", headers=env.r.headers).status_code == 404
    assert env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", sha) == 1
    wipe(env, "iphone:voice")
    assert env.http.get(path, headers=env.r.headers).status_code == 404
    assert env.http.get(f"/v1/records/{seq}", headers=env.r.headers).status_code == 404
    assert phone.memos([uid(1), uid(2)]) == [{"ext_id": uid(1), "status": "erased"}]
    again = paired()
    assert again.memos([uid(1)]) == [{"ext_id": uid(1), "status": "erased"}]
    allowed(env, "iphone:voice", az.ACCESS, az.DENY, again.device_id)
    with pytest.raises(ApiError) as e:
        again.memos([uid(1)])
    assert e.value.status == 403


def test_marker_arrives_before_voice_and_mixed_phone_retry(env, paired):
    phone = paired()
    phone.upload([retired()])
    memo = stored_audio(phone)
    out = phone.upload([memo, note(3, source="iphone:manual")])
    assert out["records"] == 2 and out["new"] == 1 and out["refused"] == 1
    assert not rows(env, kind="voice.memo")
    assert [r["ext_id"] for r in rows(env, kind="owner.note")] == [uid(3)]
    assert env.scalar("SELECT count(*) FROM records WHERE kind='voice.memo' AND NOT gone") == 0


def test_early_marker_never_purges_another_device_or_wrong_time(env, paired):
    phone, other = paired(), paired()
    phone.upload([retired()])
    for sender, shifts in [(other, 0), (phone, 1)]:
        memo = stored_audio(sender)
        for key in ("t_event_ms", "t_event_end_ms"):
            memo[key] += shifts
        with pytest.raises(ApiError) as err:
            sender.upload([memo])
        assert err.value.status == 422  # 不可回 refused，否则发送端会丢掉自己的原件
    memo = stored_audio(phone)
    allowed(env, "iphone:voice", az.COLLECT, az.REVOKE)
    with pytest.raises(ApiError) as err:
        phone.upload([memo])
    assert err.value.status == 403
    assert env.scalar("SELECT count(*) FROM records") == 1


@pytest.mark.parametrize(("platform", "source"), [("ios", "iphone:manual"), ("macos", "mac:manual")])
def test_confirmed_erasure_on_the_original_or_paired_again_device(env, paired, platform, source):
    device = paired(platform)
    other = paired("macos" if platform == "ios" else "ios")
    device.upload([correction(source=source), note(source=source)])
    assert device.memos([uid(1)], "owner.note") == []
    wipe(env, source)
    for requester in [device, paired(platform)]:
        for kind, n in [("owner.note", 1), ("owner.correction", 2)]:
            ids = [uid(1), uid(2), uid(3)]
            assert requester.memos(ids, kind) == [{"ext_id": uid(n), "status": "erased"}]
            assert other.memos(ids, kind) == []
        allowed(env, source, az.ACCESS, az.REVOKE, requester.device_id)
        with pytest.raises(ApiError) as e:
            requester.memos([uid(1)], "owner.note")
        assert e.value.status == 403


def test_legacy_device_tokens_cannot_register_a_new_platform(env):
    old = desktop(env, "server")
    with pytest.raises(UploadError) as e:
        old.exchange(["mac:activity"])
    assert e.value.status == 403
    with pytest.raises(UploadError) as e:
        old.upload([interval()])
    assert e.value.status == 422
    assert env.scalar("SELECT count(*) FROM records") == 0


def test_scopes_replay_and_explicit_denials(env, paired):
    authorized = paired()
    line = note(1, text="original", source="iphone:manual")
    assert authorized.upload([line])["new"] == 1
    for activity in (az.COLLECT, az.RETAIN):
        allowed(env, line["source"], activity, az.REVOKE)
        with pytest.raises(ApiError) as error:
            authorized.upload([line])
        assert error.value.status == 403
        assert len(rows(env, source=line["source"])) == 1
        allowed(env, line["source"], activity, az.ALLOW)
    assert authorized.upload([line])["new"] == 1  # 原批次回执
    allowed(env, line["source"], az.ACCESS, az.DENY, az.ANY)
    assert not rows(env, source=line["source"])
    assert authorized.upload([note(2, source=line["source"])])["new"] == 1
    with env.pool.connection() as conn:
        auth.revoke_device(conn, authorized.device_id)
    with pytest.raises(OuterError) as e:
        authorized.upload([line])
    assert e.value.status in (401, 403)
    assert env.scalar("SELECT count(*) FROM records WHERE source_id=%s", line["source"]) == 2


def test_no_automatic_network_or_device_sources(env, paired):
    phone = paired()
    old = ("iphone:health", "iphone:calendar", "iphone:motion", "iphone:usage", "iphone:location", "mac:screen",
           "mac:mail", "mac:git", "mac:codex", "mac:browser", "windows:activity", "iphone:chat")
    for source in old:
        with pytest.raises(ApiError) as e:
            phone.upload([note(4, source="iphone:manual"), {**note(5, source=source), "kind": "location.point"}])
        assert e.value.status == 422 and e.value.body["bad"][0]["line"] == 2
    with pytest.raises(UploadError) as e:
        env.w.exchange(["mac:activity", "windows:activity"])
    assert e.value.status == 403
    for caller, row in [(env.w, visit()), (desktop(env, "windows"), note(1)), (env.w, gap())]:
        with pytest.raises(UploadError) as e:
            caller.upload([row])
        assert e.value.status == 422
    assert not env.scalar("SELECT count(*) FROM records")
    assert not env.scalar("SELECT count(*) FROM batches")


@pytest.mark.unapproved
def test_no_decision_never_implies_permission(env, paired):
    phone = paired()
    source = "iphone:manual"
    for action in [az.COLLECT, az.RETAIN]:
        with pytest.raises(ApiError) as e:
            phone.upload([note(1, source=source)])
        assert e.value.status == 403
        allowed(env, source, action, az.ALLOW)
    phone.upload([note(1, source=source)])
    assert not rows(env)
    with pytest.raises(ApiError) as e:
        phone.memos([uid(1)], "owner.note")
    assert e.value.status == 403
    allowed(env, source, az.ACCESS, az.ALLOW, az.ANY)
    assert len(rows(env)) == 1
    allowed(env, source, az.ACCESS, az.REVOKE, az.ANY)
    assert not rows(env)


def test_all_revisions_of_overlapping_desktop_intervals_are_erased(env):
    previous = {**interval(), "t_event_ms": T - 1000, "t_event_end_ms": T}
    overlap = {**interval(2), "t_event_ms": T - 1000, "t_event_end_ms": T + 1}
    later = {**interval(3), "t_event_ms": T + 1}
    env.w.upload([previous, overlap, later])
    wipe(env, "mac:activity")
    env.w.upload([overlap])
    assert {r["ext_id"] for r in rows(env, source="mac:activity")} == {uid(1), uid(3)}


def test_original_and_effective_text_when_corrections_arrive_late(env):
    note1 = note(1, "周二到访")
    early = {**correction(2, text="周三"), "t_event_ms": T + 100, "t_captured_ms": T + 100}
    late = {**correction(3, text="周四"), "t_event_ms": T + 200, "t_captured_ms": T + 200}
    env.w.upload([note1, late, note(4, "周二到访")])
    env.w.upload([early])
    seqs = {r["ext_id"]: r["seq"] for r in rows(env)}

    def open_note(n):
        return env.r.get(f"/v1/records/{seqs[uid(n)]}")

    def effective():
        record = open_note(1)
        assert record["payload"] == note1["payload"]
        seq = record["effective_seq"]
        return env.r.get(f"/v1/records/{seq}")["payload"]["text"]

    assert effective() == "周四"
    assert open_note(1)["corrections"] == [seqs[uid(2)], seqs[uid(3)]]
    assert open_note(4)["effective_seq"] == seqs[uid(4)] and not open_note(4)["corrections"]
    wipe(env, "mac:manual", T + 200, T + 201)
    assert effective() == "周三"
    wipe(env, "mac:manual", T + 100, T + 101)
    assert effective() == "周二到访"


def test_legacy_window_is_not_widened_on_an_unrelated_arrival(env, paired):
    # 旧版按开始时间删，保留跨过窗口的到访与录音。这里只模拟它留下的范围。
    phone = paired()
    stay = visit(left=T + 500, t_captured_ms=T + 501)
    spoken = stored_audio(phone)
    phone.upload([stay, spoken])
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO erase_scopes (erase_seq, runs, t_from, t_to) VALUES (999, ARRAY[999], %s, %s)",
                     (at(T + 50), at(T + 80)))
    env.w.upload([{**note(8), "t_event_ms": T + 60}])
    phone.upload([stay])
    assert {r["kind"] for r in rows(env, source="iphone:location")} == {"location.visit"}
    assert {r["kind"] for r in rows(env, source="iphone:voice")} == {"voice.memo"}
    assert not rows(env, source="mac:manual")
    # 同一范围内新收到一个更早开始、后来才知道结束的到访。
    phone.upload([visit(came=T - 20)])
    phone.upload([visit(came=T - 20, left=T + 500, t_captured_ms=T + 600)])
    assert [r["ext_id"] for r in rows(env, source="iphone:location")] == [stay["ext_id"]]


def test_revoked_voice_never_finishes_and_partial_is_collected(env, paired):
    from local_helper.secretary import uploads
    phone = paired()
    data = synthetic_aac(48)
    sha = hashlib.sha256(data).hexdigest()
    phone.put_chunk(sha, 0, len(data), data[:240])
    path = uploads.part_path(env.ctx.blobs, phone.device_id, sha)
    assert path.read_bytes() == data[:240]
    allowed(env, "iphone:voice", az.RETAIN, az.REVOKE)
    with pytest.raises(ApiError) as error:
        phone.put_chunk(sha, 240, len(data), data[240:])
    assert error.value.status == 403
    uploads.gc(env.pool, env.ctx.blobs)
    assert not path.exists() and not env.scalar("SELECT count(*) FROM uploads")
    assert not env.scalar("SELECT count(*) FROM blobs")


def test_orphaned_audio_does_not_become_a_readable_file(env, paired):
    from local_helper.secretary import uploads
    phone = paired()
    sha = phone.put_file(synthetic_aac())
    path = f"/v1/blobs/sha256:{sha}"
    assert env.http.get(path, headers=env.r.headers).status_code == 404
    with env.pool.connection() as conn:
        auth.revoke_device(conn, phone.device_id)
    uploads.gc(env.pool, env.ctx.blobs)
    assert not env.scalar("SELECT count(*) FROM uploaded") and not env.scalar("SELECT count(*) FROM blobs")


def test_a_denied_desktop_batch_leaves_a_waiting_recording_alone(env, paired):
    """手机传完了录音，记录还没到。桌面送来不准的一批，写着同一个指纹：不收，也不碰那个文件，手机的记录随后照收。"""
    phone = paired()
    data = synthetic_aac(64)
    memo = stored_audio(phone, data=data)
    sha = memo["blobs"][0]["sha256"]
    allowed(env, "mac:activity", az.COLLECT, az.REVOKE)
    with pytest.raises(UploadError) as e:
        env.w.upload([{**interval(), "blobs": memo["blobs"]}])
    assert e.value.status == 403
    assert phone.held([sha])["held"] == [sha]
    assert phone.upload([memo])["new"] == 1
    assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).content == data
    assert not rows(env, source="mac:activity")


def test_a_withdrawn_batch_drops_only_its_own_devices_waiting_recording(env, paired):
    """撤权以后送来的一批：自己传完、没有记录用的当场删；里面写着别的手机的，不碰。直接交给收件：平常入口先看一遍准不准（uploads.settle），
    这里是它看完、收件以前才撤权的那一种。"""
    phone, other = paired(), paired()
    lines = [stored_audio(phone, 1, synthetic_aac(16)), stored_audio(other, 2, synthetic_aac(24))]
    mine, theirs = (r["blobs"][0]["sha256"] for r in lines)
    allowed(env, "iphone:voice", az.RETAIN, az.REVOKE)
    raw = b"".join(json.dumps(r).encode() + b"\n" for r in lines)
    with env.pool.connection() as conn, pytest.raises(az.NotAuthorized):
        ingest.append_batch(conn, env.ctx.blobs, phone.device_id, ingest.sha256_hex(raw), raw, 1 << 20, header=False)
    assert [env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", sha) for sha in (mine, theirs)] == [0, 1]
    assert [env.ctx.blobs.has(blob_key(sha)) for sha in (mine, theirs)] == [False, True]
    assert not env.scalar("SELECT count(*) FROM records")


def test_desktop_exchange_revocation_and_gap_delivery(env):
    from collectors import desktop as observer

    for client, system in ((env.w, "mac"), (desktop(env, "windows"), "windows")):
        source = system + ":activity"
        observer.ask(client, source)
        observer.deliver(client, [interval(source=source), gap(4, "restart", source)])
        allowed(env, source, az.COLLECT, az.REVOKE)
        with pytest.raises(UploadError) as e:
            observer.ask(client, source)
        assert e.value.status == 403
        with pytest.raises(UploadError) as e:
            observer.deliver(client, [interval(3, source=source)])
        assert e.value.status == 403
        assert len(rows(env, source=source)) == 2
        assert {item["state"] for item in env.r.get("/v1/coverage", source=source)["items"]} == {"not_allowed"}


def half_year():
    """183 天，每天两组活动和缺口、一次到访、两条原话和各一条更正。"""
    mac, win, phone = [], [], []
    for day in range(183):
        stamp = T + day * 86_400_000
        i = day * 10
        mac.extend([interval(i), gap(i + 1, source="mac:activity"), note(i + 2, f"第 {day} 天"), correction(i + 3, i + 2)])
        win.extend([interval(i + 4, source="windows:activity"), gap(i + 5)])
        phone.extend([visit(stamp, stamp + 6000), note(i + 6, "同名的人", "iphone:manual"), correction(i + 7, i + 6, source="iphone:manual")])
        for record in mac[-4:] + win[-2:] + phone[-3:]:
            start = stamp + {"activity.gap": 1000, "owner.correction": 2000}.get(record["kind"], 0)
            record.update(t_event_ms=start, t_captured_ms=stamp + 7000)
            if "t_event_end_ms" in record and record["kind"] != "location.visit":
                record["t_event_end_ms"] = start + 1000
    return mac, win, phone


def test_every_day_can_be_read_back_across_pages_after_retry(env, paired):
    expected = {}
    for writer, records in zip((env.w, desktop(env, "windows"), paired()), half_year(), strict=True):
        for end in range(len(records), 0, -90):  # 最早的记录最后补送
            block = records[max(0, end - 90):end]
            assert writer.upload(block)["new"] == len(block)
            writer.upload(block)
        for r in records:
            expected[r["source"], r["kind"], r["ext_id"]] = r
    assert len(expected) == 183 * 9
    seen = {}
    for offset in range(0, len(expected), 137):
        for row in rows(env, offset=offset, limit=137, order="asc"):
            key = row["source"], row["kind"], row["ext_id"]
            assert key not in seen
            seen[key] = row["device_id"]
            record = expected[key]
            assert row["payload"] == record["payload"]
            for field in ("t_event", "t_captured", "t_event_end"):
                ms = record.get(field + "_ms")
                assert (datetime.fromisoformat(row[field]) if row[field] else None) == (at(ms) if ms else None)
    assert seen.keys() == expected.keys() and len(set(seen.values())) == 3
    assert not rows(env, offset=len(expected))
