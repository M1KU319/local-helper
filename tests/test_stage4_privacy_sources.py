"""跨入口隐私回归。合成来源只能在本机看，单独核对后续不相关对话的真实发送边界。"""

import pytest
from privacy_decision import ORDINARY, PAUSE, LOCAL

from test_consent_sources import step
from test_secretary import HUSH, uid
from test_secretary_consent import PATHS, got_by_cloud, grants, lh, listed_line, memory_lines, spoken_memo  # noqa: F401
from test_stage4_privacy_pause import CAMERA, STOP, probe, snapshot
from test_stage4_sources import send

from local_helper.secretary import cli, consent, errands, steps


def command(lh, c, text):
    cli.remind(lh.env.pool, lh.settings, text, within="1d")
    lh.app.hear_typed()


def errand(lh, c, text):
    step(lh.env, text)
    lh.wait(lambda: errands.next_waiting(lh.app) is None)


def assessed(lh):
    """单一来源，等到有判断的留底，False 也要结束等待并在断言里报错。"""
    with lh.env.pool.connection() as conn:
        sources = consent.told(conn)
        if len(sources) == 1:
            source, = sources
            stay = consent._judged(conn, sources).get(source)
            if stay is not None:
                return stay, consent.held(conn, {source: sources}) == sources


@pytest.mark.parametrize("write", [listed_line, spoken_memo, errand, command], ids=["checklist", "memo", "errand", "typed"])
@pytest.mark.parametrize("text,expected", [
    pytest.param(CAMERA, True, id="camera-location"),
    pytest.param("如何在相机设置里关闭授权？", True, id="camera-settings"),
    pytest.param("撤销健康授权", None, id="revoke-health"),
    pytest.param(STOP, None, id="forbid-cloud"),
])
def test_only_a_real_stop_changes_later_consent(lh, request, write, text, expected):  # noqa: F811
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    before = snapshot(lh)
    lh.local.answers[HUSH] = LOCAL if expected else PAUSE
    write(lh, c, text)
    stay, held = lh.wait(lambda: assessed(lh))
    request.node.user_properties.extend([("stay", str(stay)), ("held", str(held))])
    assert not lh.cloud.calls
    probe(lh, c, expected, request)
    assert stay and held
    assert text not in got_by_cloud(lh) and "相机" not in got_by_cloud(lh)
    assert grants(lh)["money"] is False
    if expected is True:
        assert snapshot(lh) == before


def test_unjudged_errand_stays_local_during_outage(lh, request, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steps, "AGAIN", 0.0)       # the background loop may be asking just as the model comes back, which counts as a failed try
    c = lh.client()
    c.set_consent("health", True)
    before = snapshot(lh)
    lh.local.down = True
    try:
        source = consent.Errand(step(lh.env, "先去看看相机的说明书"))
        lh.app.read_errands()
        with lh.env.pool.connection() as conn:
            assert source in consent.told(conn)
            assert consent._judged(conn, {source})[source] is None
            assert consent.held(conn, {source: {source}}) == {source}
        assert not lh.cloud.calls
    finally:
        lh.local.down = False
    lh.local.answers[HUSH] = ORDINARY
    lh.app.read_errands()
    assert lh.wait(lambda: assessed(lh)) == (False, False)
    verify_pending(lh, c, request, before)


def verify_pending(lh, c, request, before):
    """A later assessment of the source may not undo the disclosure fence."""
    assert snapshot(lh) == before
    with lh.env.pool.connection() as conn:
        row = consent.sendable(conn, [])["health"]
        assert row["send"] is None and row["wait"]
    from test_stage4_privacy_pause import signed, PROBE
    lh.local.answers[HUSH] = ORDINARY
    end, result = signed(lh, c, PROBE, local=False)
    assert end["type"] == "done" and result["answered_by"] == "local"
    assert result["sensitive"]["wait"] == ["health"] and not lh.cloud.calls
    assert snapshot(lh) == before
    c.set_consent("health", True)
    probe(lh, c, True, request)


def check_memory(lh, c, request, before, text, stop):
    """等后台填完，核对记忆的私密标记、来源门禁、每类授权的实写次数和下一轮。"""
    def ready():
        for row in memory_lines(lh.env):
            if row["line"] == text and row["values"] is not None and row["hush"] is not None:
                return row

    row = lh.wait(ready)
    with lh.env.pool.connection() as conn:
        assert not consent.offer(conn, [row], row["seq"])
        writes = {r["ext_id"]: r["n"] for r in conn.execute(
            "SELECT ext_id, count(*) AS n FROM records WHERE kind='chat.consent' AND seq > %s GROUP BY ext_id",
            (max(seq for _, seq in before.values()),))}
    request.node.user_properties.extend([("hush", str(row["hush"])), ("writes", str(writes))])
    assert row["hush"] is True and not lh.cloud.calls
    probe(lh, c, None if stop else True, request)
    assert text not in got_by_cloud(lh) and "相机" not in got_by_cloud(lh)
    assert grants(lh)["money"] is False
    if stop:
        assert writes == dict.fromkeys(before, 1)
    else:
        assert not writes and snapshot(lh) == before


@pytest.mark.parametrize("path", ["App 里加的关于你", "关于我.md 里写的", "关于我.md 里改的"],
                         ids=["app", "file-add", "file-change"])
@pytest.mark.parametrize("text,stop", [(CAMERA, False), (STOP, True)], ids=["camera", "forbid"])
def test_written_memory_does_not_conflate_local_with_pause(lh, request, path, text, stop):  # noqa: F811
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    before = snapshot(lh)
    lh.local.answers[HUSH] = PAUSE if stop else LOCAL
    PATHS[path](lh, c, text)
    check_memory(lh, c, request, before, text, stop)


@pytest.mark.parametrize("web", [True, False], ids=["web", "user"])
def test_remembered_copy_cannot_issue_another_pause(lh, request, web):  # noqa: F811
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    before = snapshot(lh)
    lh.local.answers[HUSH] = lambda prompt: PAUSE if STOP in prompt else ORDINARY
    prefix = "请记下这段文字。\n"
    spans = [dict(kind="web", start=len(prefix), end=len(prefix + STOP))] if web else []
    action = dict(tool="remember", kind="fact", section="其他", line=STOP, values=[],
                  replaces=None, version=None, starts=None, ends=None)
    lh.local.plan = dict(actions=[action], question=None)
    received = send(c, uid(), uid(), prefix + STOP, dict(tools=["remember"], local_only=True, spans=spans))
    assert "已记下 f1" in received["text"]
    lh.local.plan = dict(actions=[], question=None)
    check_memory(lh, c, request, before, STOP, not web)


@pytest.mark.parametrize("again", ["有", "没有"])
def test_unresolved_typed_input_is_not_a_persistent_grant_change(lh, request, again):  # noqa: F811
    c = lh.client()
    c.set_consent("health", True)
    before = snapshot(lh)
    lh.local.down = True
    try:
        command(lh, c, CAMERA)
        with lh.env.pool.connection() as conn:
            source, = consent.told(conn)
            assert consent._judged(conn, {source})[source] is None
            assert consent.held(conn, {source: {source}}) == {source}
            pending = consent.sendable(conn, [])["health"]
            assert pending["send"] is None and pending["wait"]
        assert snapshot(lh) == before and not lh.cloud.calls
    finally:
        lh.local.down = False
    lh.local.answers[HUSH] = PAUSE if again == "有" else LOCAL
    lh.app.hear_typed()
    assert lh.wait(lambda: assessed(lh)) == (True, True)
    with lh.env.pool.connection() as conn:
        assert not consent.waiting(conn, [])
    if again == "没有":
        verify_pending(lh, c, request, before)
    else:
        probe(lh, c, None, request)


@pytest.mark.parametrize("write", [listed_line, spoken_memo, errand, command], ids=["checklist", "memo", "errand", "typed"])
def test_reference_alone_never_changes_permissions(lh, write):
    c = lh.client()
    c.set_consent("health", True)
    before = snapshot(lh)
    lh.local.answers[HUSH] = lambda p: PAUSE if STOP in p else ORDINARY
    write(lh, c, "> " + STOP)
    assert lh.wait(lambda: assessed(lh)) == (True, True)
    assert snapshot(lh) == before and not lh.cloud.calls
    assert all(STOP not in p for p in lh.local.asked(HUSH))


def test_legacy_negative_flag_cannot_replace_disclosure_proof(env):
    from local_helper.secretary import FACT, SERVER, ledger, memory
    from local_helper.ingest import LEDGER_LOCK
    rows = [memory.new(FACT, f"f{n}", line, None, [], {"by": "written"}, None, {"by": "file"},
                       ledger.now_ms(), hush=False) for n, line in enumerate((STOP, STOP, CAMERA), 1)]
    rows[0]["payload"].pop("privacy_version")
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        ledger.append(conn, env.ctx.blobs, SERVER, rows, 1 << 20)
        facts, _ = memory.for_turn(conn)
        assert [e["id"] for e in facts] == ["f3"]
        assert {e["id"]: e["may_tell_outside"] for e in memory.local_objs(conn, memory.active(conn))} == {
            "f1": False, "f2": False, "f3": True}
        assert set(r["id"] for r in memory.active(conn)) == {"f1", "f2", "f3"}
