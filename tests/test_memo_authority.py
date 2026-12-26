"""真实签名入口与临时账本。只模拟转写、推理、推送，不使用任何用户资料。"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from privacy_decision import PAUSE
from test_secretary import HUSH, INFERRED, MEMO, Lh, revoke
from test_secretary_consent import grants
from test_secretary_memos import SOURCE, at, followup, memo_item, memo_messages, record, reminders, transcribe_all, upload
from test_voice import FakeAsr, memo, sha

from local_helper import erase
from local_helper.contracts import Conflict
from local_helper.gateway import Erased
from local_helper.secretary import REMINDER, ledger, memos, server


@pytest.fixture
def desk(env, tmp_path, monkeypatch):
    # 关掉自动唤醒，用相同的入口同步执行，精确控制撤权发生的时刻。
    drain = server.Entrance.screen_memos
    monkeypatch.setattr(server.Entrance, "screen_memos", lambda self: None)
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    h.drain = lambda app=h.app: drain(app)
    h.t = datetime.now().astimezone() - timedelta(hours=1)
    h.local.answers[MEMO] = {"reminders": [memo_item(0, "合成提醒", at(h.t, 1, 12))]}
    h.local.answers[INFERRED] = {"followups": [followup(0, "合成跟进", at(h.t, 2, 15))]}
    try:
        yield h
    finally:
        if h.thread.is_alive():
            h.stop()


def queue(h, c):
    ext, audio = upload(h, c, ["虚构音频用于授权回放"], h.t)
    transcribe_all(h)
    return ext, audio


@pytest.mark.parametrize("phase,count,notified", [
    ("normal", 2, True), ("before", 0, False), ("during", 0, False),
    ("inferred", 1, False), ("finish", 2, False), ("after", 2, True),
])
def test_signed_memo_revocation_at_each_commit(desk, env, monkeypatch, phase, count, notified):
    c = desk.client()
    desk.client().push_token("73" * 32)  # 另一台仍授权，不能因接收端也撤权而掩盖通知
    ext, _ = queue(desk, c)
    job = memos.next_waiting(desk.app)

    def cancel():
        revoke(env, c.device_id)

    if phase == "before":
        cancel()
    if phase in ("during", "inferred"):
        name = MEMO if phase == "during" else INFERRED
        answer = desk.local.answers[name]
        desk.local.answers[name] = lambda prompt: cancel() or answer
    if phase == "finish":
        write = desk.app.write

        def changed(*args, **kwargs):
            if kwargs.get("memo") and not kwargs.get("step"):
                cancel()
            return write(*args, **kwargs)

        monkeypatch.setattr(desk.app, "write", changed)
    desk.drain()
    if phase == "after":
        cancel()
    desk.drain()
    actual = reminders(desk)
    assert len(actual) == count
    assert sorted(x["origin"] for x in actual) == sorted(["heard", "inferred"][:count])
    assert len([x for x in memo_messages(desk) if x["reason"] == "memo"]) == int(notified)
    assert desk.scalar("SELECT count(*) FROM records WHERE kind='audit.memo'") == int(notified)
    assert memos.next_waiting(desk.app) is None
    if notified:
        desk.wait(lambda: desk.scalar("SELECT count(*) FROM records WHERE kind='push.sent'"))
    assert len(desk.apns.got) == int(notified)
    if not notified:
        denied = desk.scalar("SELECT result FROM job_steps WHERE record_seq=%s AND result->>'error'='revoked'", job["record_seq"])
        assert denied and "虚构音频" not in str(denied)
    else:
        assert desk.scalar("SELECT count(*) FROM memo_screens WHERE ext_id=%s", ext) == 1


@pytest.mark.parametrize("scope", ["write", "admin", "revoked"])
def test_unsigned_collector_respects_original_write_scope(desk, env, scope):
    if scope == "admin":
        with env.pool.connection() as conn:
            conn.execute("UPDATE tokens SET scopes=ARRAY['admin'] WHERE 'write'=ANY(scopes)")
    row = memo(env, "音频样本", desk.t.isoformat())
    env.w.upload([row])
    desk.asr.said[sha(row)] = ["采集器授权样本"]
    env.project()
    transcribe_all(desk)
    if scope == "revoked":
        with env.pool.connection() as conn:
            conn.execute("UPDATE tokens SET revoked_at=now() WHERE 'write'=ANY(scopes)")
    desk.drain()
    assert len(reminders(desk)) == (0 if scope == "revoked" else 2)
    assert len([x for x in memo_messages(desk) if x["reason"] == "memo"]) == int(scope != "revoked")
    assert memos.next_waiting(desk.app) is None


def test_revoked_step_does_not_resume_or_block_another_source(desk, env):
    bad = desk.client()
    queue(desk, bad)
    good = desk.client()
    other, _ = queue(desk, good)
    revoke(env, bad.device_id)
    desk.drain()
    assert desk.scalar("SELECT json_agg(payload->'memo'->>'ext_id') FROM records WHERE kind=%s", REMINDER) == [other, other]
    assert len([x for x in memo_messages(desk) if x["reason"] == "memo"]) == 1
    assert memos.next_waiting(desk.app) is None


@pytest.mark.parametrize("revoked", [True, False])
def test_retry_after_restart_respects_existing_commit_and_authorization(desk, env, tmp_path, revoked):
    c = desk.client()
    queue(desk, c)
    desk.local.answers[INFERRED] = "{"
    desk.drain()
    assert [x["origin"] for x in reminders(desk)] == ["heard"]
    assert desk.scalar("SELECT count(*) FROM job_steps WHERE NOT done AND tries=1") == 1
    desk.stop()
    if revoked:
        revoke(env, c.device_id)
    with env.pool.connection() as conn:
        conn.execute("UPDATE job_steps SET tried_at=now()-interval '1 hour'")
    fresh = Lh(env, tmp_path)
    try:
        fresh.local.answers[INFERRED] = {"followups": [followup(0, "重试跟进", at(desk.t, 2, 15))]}
        desk.drain(fresh.app)
        desk.drain(fresh.app)
        assert [x["origin"] for x in reminders(fresh)] == (["heard"] if revoked else ["heard", "inferred"])
        assert len([p for p in memo_messages(fresh) if p["reason"] == "memo"]) == int(not revoked)
        assert len(fresh.local.asked(INFERRED)) == int(not revoked)
        assert not fresh.local.asked(MEMO)
        assert memos.next_waiting(fresh.app) is None
        if revoked:
            assert desk.scalar("SELECT count(*) FROM job_steps WHERE result->>'error'='revoked'") == 1
            scope = erase.Scope(desk.t - timedelta(minutes=1), desk.t + timedelta(minutes=1), source=SOURCE)
            erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
            fresh.app.catch_up()
            assert not reminders(fresh)
            assert not desk.scalar("SELECT count(*) FROM job_steps")
    finally:
        fresh.stop()


def test_revoked_while_judging_privacy_cannot_change_consent(desk, env):
    c = desk.client()
    c.set_consent("health", True)
    desk.t = datetime.now().astimezone()
    queue(desk, c)

    def hush(prompt):
        revoke(env, c.device_id)
        return PAUSE

    desk.local.answers[HUSH] = hush
    desk.drain()
    assert any("虚构音频用于授权回放" in prompt for prompt in desk.local.asked(HUSH))
    assert grants(desk)["health"] is True
    assert not reminders(desk)
    assert not [p for p in memo_messages(desk) if p["reason"] == "memo"]


@pytest.mark.parametrize("changed", ["audio", "segment", "device", "version"])
def test_pending_memo_cannot_retarget_or_outlive_its_version(desk, changed):
    c = desk.client()
    ext, _ = queue(desk, c)
    job = memos.next_waiting(desk.app)
    if changed == "audio":
        job["audio_sha256"] = "0" * 64
    if changed == "segment":
        job["segments"][0]["text"] = "虚构替换段"
    if changed == "device":
        job["device_id"] = desk.client().device_id
    if changed == "version":
        audio = c.put_file(b"synthetic-new-voice", "audio/aac")
        c.upload([{**record(ext, audio, desk.t), "t_captured_ms": ledger.now_ms()}])
    with pytest.raises((Erased, Conflict)):
        desk.app.write([], since=None, memo=job, step=(memos.step_name(job, job["segments"], "stay"), {"stay": False}))
    assert not desk.scalar("SELECT count(*) FROM job_steps")
    assert not reminders(desk)


@pytest.mark.parametrize("tamper", ["missing", "target", "part"])
def test_memo_effect_requires_an_authorized_matching_claim(desk, tamper):
    queue(desk, desk.client())
    job = memos.next_waiting(desk.app)
    start = job["t_event"].astimezone(ZoneInfo(memos.zone_of(job["tz_offset_min"], job["t_event"])))
    build, out, since = memos._asked(desk.app, job, job["segments"], start)
    recs = build()
    step = memos.step_name(job, job["segments"], "asked")
    if tamper == "target":
        recs[0]["payload"]["memo"]["ext_id"] = "another"
    if tamper == "part":
        recs[0]["payload"]["memo"]["at_s"] += 99
    with pytest.raises(Conflict, match="unauthorized"):
        desk.app.write(recs, since=since, **({} if tamper == "missing" else {"memo": job, "step": (step, out)}))
    assert not desk.scalar("SELECT count(*) FROM job_steps")
    assert not desk.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER)
