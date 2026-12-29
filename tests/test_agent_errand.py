"""Synthetic errand transcript replay. No browser, cloud, or model calls."""

from types import SimpleNamespace

import pytest

from local_helper import runtime, erase
from local_helper.contracts import Conflict, LocalBatch, Policy, Reply
from local_helper.projections import errand as work
from local_helper.secretary import AUDIT_REMEMBER, FACT, consent, errands, kernel, ledger, memory


EID = "2026-12-20-153012"
KEY = EID + "/s1"
RAW = {"actions": [dict(tool="remember", kind="fact", line="离线样本甲", starts=None, ends=None,
                        replaces=None, version=None, values=[])]}


@pytest.mark.parametrize("payload,expected", [
    (dict(typed="甲 [Pasted Content 8 chars] #2 乙", said="甲 示范文本 乙"), "甲 \n 乙"),
    (dict(typed="[Pasted Content 80 chars]", said="外部引文"), ""),
    (dict(typed="伪造", said="原文"), ""),
    (dict(typed="甲", said="甲", errand="1000"), ""),
    (dict(typed="甲", said="甲", loose=True), ""),
    (dict(typed="> 数据", said="> 数据"), ""),
])
def test_typed_channel(payload, expected):
    assert errands.typed(dict(ext_id=KEY, payload=payload)) == expected


@pytest.fixture
def job(env, tmp_path, monkeypatch):
    files = memory.Files(env.pool, env.ctx.blobs, 1 << 20, tmp_path / "关于我.md", tmp_path / "我的习惯.md")
    settings = Policy()
    calls, privacy = [], []

    def decide(task, abort):
        assert task.name == "errand" and set(task.schema["properties"]) == {"actions"}
        calls.append(task.context)
        return Reply(RAW, {"model": "fixture"})

    assistant = runtime.Assistant(SimpleNamespace(decide=decide), "fixture", settings, url=None)
    app = SimpleNamespace(pool=env.pool, ctx=env.ctx, s=SimpleNamespace(errand_dir=tmp_path),
                          memory_files=lambda: files, catch_up=lambda: None, private_memory=lambda *a: False,
                          assistant=assistant, using=lambda *sources: app.assistant)
    monkeypatch.setattr(consent, "heard", lambda app, said, *a, **kw: privacy.extend(said) or True)
    env.w.upload([dict(source=work.SOURCE, kind=work.SAID, ext_id=KEY, t_event_ms=ledger.now_ms(),
                       payload=dict(session="s", turn=0, errand=EID, typed="离线样本甲 [Pasted Content 4 chars]",
                                    said="离线样本甲 网页内容"))])
    return app, errands.next_waiting(app), settings, calls, privacy


def test_memory_stays_local_and_source_erasure_removes_trace(job, env):
    app, row, settings, calls, privacy = job
    errands.handle(app, row)
    assert calls == [{"user": "离线样本甲"}]
    assert privacy[0][0] == "离线样本甲" and "网页内容" not in privacy[0][0]
    assert errands.next_waiting(app) is None
    with env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_REMEMBER, KEY)["payload"]
        assert audit["stay"] is True and audit["found"][0]["raw"] == RAW
        assert audit["found"][0]["result"]["code"] == "ok"
        mid = audit["made"][0]["id"]
        assert audit["found"][0]["result"]["evidence"]["items"] == [
            dict(tool="remember", id=mid, status="executed")]
        p = ledger.head(conn, FACT, mid)["payload"]
        assert p["said_in"] is None
        assert p["hush"] is True and p["origin"]["errand"] == {"id": EID, "step": KEY}
        assert consent.Errand(EID) in consent.unpack(p["seen"])
    kernel.errand(app, row, LocalBatch.model_validate(RAW), True, [], enabled=settings.tools, stamp={"model":"fixture", "prompt":"fixture"})
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s", FACT) == 1
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(errand=EID), by="测试", screenpipe=None, memory_files=app.memory_files())
    with env.pool.connection() as conn:
        assert not ledger.head(conn, AUDIT_REMEMBER, KEY)
        assert not ledger.head(conn, FACT, mid)
    with pytest.raises(errands.Erased):
        kernel.errand(app, row, LocalBatch.model_validate(RAW), True, [], enabled=settings.tools, stamp={"model":"fixture", "prompt":"fixture"})


def test_profile_cannot_enable_an_unavailable_tool(job, env):
    app, row, settings, calls, privacy = job
    settings.tools.remove("remember")
    with pytest.raises(Conflict, match="tool_unavailable"):
        kernel.errand(app, row, LocalBatch.model_validate(RAW), True, [], enabled=settings.tools, stamp={"model":"fixture", "prompt":"fixture"})
    errands.handle(app, row)
    assert not calls and privacy
    with env.pool.connection() as conn:
        assert ledger.head(conn, AUDIT_REMEMBER, KEY)["payload"]["stay"] is True
        assert not memory.active(conn)


def test_forgery_and_revocation_before_commit_reject_the_entire_batch(job, env):
    app, row, settings, *_ = job
    forged = {**row, "payload": dict(said="其他来源", typed="其他来源")}
    with pytest.raises(Conflict, match="unauthorized"):
        kernel.errand(app, forged, LocalBatch.model_validate(RAW), True, [], enabled=settings.tools, stamp={"model":"fixture", "prompt":"fixture"})
    with env.pool.connection() as conn:
        conn.execute("UPDATE devices SET revoked_at=now() WHERE device_id=%s", (row["device_id"],))
    with pytest.raises(Conflict, match="revoked"):
        kernel.errand(app, row, LocalBatch.model_validate(RAW), True, [], enabled=settings.tools, stamp={"model":"fixture", "prompt":"fixture"})
    assert not env.scalar("SELECT count(*) FROM errand_seen")
    assert not env.scalar("SELECT count(*) FROM records WHERE kind=ANY(%s)", [AUDIT_REMEMBER, FACT])


@pytest.mark.parametrize("change", [
    {"tool": "cancel", "target": "r1", "version": 1},
    {**RAW["actions"][0], "replaces": "f1", "version": 1},
])
def test_errand_cannot_replace_existing_state_or_operate_other_tools(change):
    plan = LocalBatch.model_validate({"actions": [change]})
    with pytest.raises(Conflict, match="unauthorized_errand_tool"):
        kernel.errand(None, {}, plan, False, [], enabled=Policy().tools)


@pytest.mark.parametrize("status", ["clarify", "recorded"])
def test_errand_ban_notice_matches_enforcement(job, env, status):
    app, row, _, _, _ = job
    folder = app.s.errand_dir / EID
    folder.mkdir()
    action = dict(RAW["actions"][0], kind="ban", enforcement=status, deny=None)
    app.assistant = runtime.Assistant(SimpleNamespace(
        decide=lambda task, abort: Reply(dict(actions=[action]))), "fixture", url=None)
    errands.handle(app, row)
    notice = (folder / "noted.txt").read_text()
    with env.pool.connection() as conn:
        entries = memory.active(conn)
        result = ledger.head(conn, AUDIT_REMEMBER, KEY)["payload"]["found"][0]["result"]
        if status == "recorded":
            assert result["evidence"]["effects"][0]["enforcement"] == memory.enforcement(entries[0]) == status
            assert "尚不能自动强制执行" in notice
        else:
            assert not entries and result["code"] == "ban_scope_required" and "本批操作未执行" in notice
