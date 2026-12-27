"""Authenticated requests, synthetic local records, no model or network dependency."""
from __future__ import annotations

import pytest
from test_agent_kernel import accepted, commit, create, head, plan
from test_secretary import lh, revoke

from local_helper.secretary import memory_actions as memory_ops
from local_helper.contracts import Conflict
from local_helper.secretary import CORRECTION, FACT, HABIT, INBOX, PROACTIVE, REMINDER, cli, consent, correct, kernel, ledger, memory, standing
from local_helper.secretary.client import ApiError


def remember(text="星沙样本一", kind="fact", **more):
    return {"tool": "remember", "line": text, "kind": kind, "replaces": None, "version": None,
            "starts": None, "ends": None, "values": [], **more}


def issue(h, device, *actions):
    return commit(h, accepted(h, device), plan(*actions)).evidence["effects"]


@pytest.mark.parametrize("kind", ["fact", "habit"])
def test_twin_tightens_privacy_and_cloud_candidates(lh, monkeypatch, kind):
    d = lh.client().device_id
    action = remember(kind=kind)
    restricted = False
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: restricted)
    key = issue(lh, d, action)[0]["id"]
    with lh.env.pool.connection() as conn:
        first = memory.head(conn, memory.KIND[kind], key)
        assert first["hush"] is False
        assert key in {e["id"] for group in memory.for_turn(conn) for e in group}
    for restricted in (True, False):
        assert not issue(lh, d, action)[0]["created"]
        with lh.env.pool.connection() as conn:
            now = memory.head(conn, memory.KIND[kind], key)
            assert now["seq"] > first["seq"] and now["hush"] is True
            assert consent.told_in(first) <= consent.told_in(now)
            assert key not in {e["id"] for group in memory.for_turn(conn) for e in group}
            assert all(x[2] is True for x in consent.written(conn, [key])[first["kind"], key])


@pytest.mark.parametrize("deny", [None, []])
@pytest.mark.parametrize("first", [True, False])
def test_no_scope_is_not_silently_enforced(lh, deny, first):
    device = lh.client().device_id
    actions = [remember(kind="ban", deny=deny), create()]
    with pytest.raises(Conflict, match="ban_scope_required"):
        issue(lh, device, *(actions if first else reversed(actions)))
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=ANY(%s)", [HABIT, REMINDER])


def test_ban_is_enforced_on_cli_and_app(lh):
    c = lh.client()
    rid = issue(lh, c.device_id, create())[0]["id"]
    issue(lh, c.device_id, remember(kind="ban", deny=["remind", "cancel", "move"]))
    with pytest.raises(Conflict, match="forbidden"):
        cli.remind(lh.env.pool, lh.settings, "未允许", within="30m")
    for patch in [{"status": "cancelled"}, {"due_ms": 2100000000000}]:
        with pytest.raises(ApiError) as err:
            c.reminder(rid, **patch)
        assert err.value.status == 403 and err.value.body["error"] == "forbidden"
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == 1


def test_previous_structured_ban(lh):
    d, files = lh.client().device_id, lh.app.memory_files()
    with memory.locked(files.pool) as conn, memory.writing(conn):
        cause = {"by": "file"}
        memory.append(files, conn, [memory.new(HABIT, "h1", "历史规则甲", None, [], {"by": "written"}, None,
                                                cause, ledger.now_ms(), hush=False, terms={"kind": standing.BAN, "deny": ["remind"]})])
    with pytest.raises(Conflict, match="forbidden"):
        issue(lh, d, create())


def test_recorded_ban_requires_explicit_state_and_cannot_override(lh):
    device = lh.client().device_id
    action = remember(kind="ban", enforcement="recorded")
    key = issue(lh, device, action)[0]["id"]
    with lh.env.pool.connection() as conn:
        rule = memory.head(conn, HABIT, key)
        assert memory.enforcement(rule) == "recorded" and memory_ops.protected(rule)
        assert not kernel.blocked([rule])
    with pytest.raises(Conflict, match="ban_scope_required"):
        issue(lh, device, action, create())
    with pytest.raises(Conflict, match="conflicting_ban"):
        issue(lh, device, dict(action, deny=["cancel"]))
    with pytest.raises(Conflict, match="ban_scope_required"):
        issue(lh, device, dict(action, enforcement="clarify"))


def test_legacy_unscoped_policy_never_claims_enforcement():
    old = dict(kind=HABIT, id="h1", line="样本", terms={"kind": standing.BAN, "deny": None})
    assert memory.enforcement(old) == "clarify"
    assert memory_ops.protected(old) and not kernel.blocked([old])
    legacy_limit = {**old, "rule": {"kind": "daily", "n": 0}}
    assert memory.enforcement(legacy_limit) == "enforced"


def test_stricter_mention_preserves_manual_owner_and_masking(lh, monkeypatch):
    c, line = lh.client(), "星沙合成样本"
    key = c.remember("fact", line)["id"]
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    issue(lh, c.device_id, remember(line))
    with lh.env.pool.connection() as conn:
        e = memory.head(conn, FACT, key)
        assert e["origin"]["by"] == "written" and e["said_in"] is None and e["hush"] is True
    c.rewrite(key, line + "2", line)
    with lh.env.pool.connection() as conn:
        assert memory.head(conn, FACT, key)["hush"] is True


def test_version_preserves_masks_and_conflicting_attributes_are_reported(lh, monkeypatch):
    d = lh.client().device_id
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    a = remember(section="工作和学习", values=[{"value": "星沙", "type": "地点"}])
    key = issue(lh, d, a)[0]["id"]
    issue(lh, d, dict(a, values=[{"value": "样本", "type": "机构"}]))
    issue(lh, d, dict(a, values=[]))
    with pytest.raises(Conflict, match="conflicting_section"):
        issue(lh, d, dict(a, section=memory.REST))
    with lh.env.pool.connection() as conn:
        head = memory.head(conn, FACT, key)
        assert head["section"] == "工作和学习"
        assert {(x["value"], x["type"]) for x in head["values"]} == {("星沙", "地点"), ("样本", "机构")}


def test_app_is_bound_to_policies_but_owner_can_remove_policy(lh):
    c = lh.client()
    entry = c.remember("fact", "测试对象")
    rule = remember(kind="ban", deny=["forget", "remember"])
    policy = issue(lh, c.device_id, rule)[0]["id"]
    for operation in (lambda: c.remember("fact", "第二项"), lambda: c.rewrite(entry["id"], None, "测试对象")):
        with pytest.raises(ApiError) as err:
            operation()
        assert err.value.status == 403 and err.value.body["error"] == "forbidden"
    c.rewrite(policy, None, rule["line"])
    assert c.remember("fact", "第二项")["line"] == "第二项"


def test_device_revoked_after_request_validation(lh, env):
    d = lh.client().device_id
    by = {"by": "app", "device_id": d}
    files = lh.app.memory_files()
    revoke(env, d)
    for op in (lambda: accepted(lh, d),
               lambda: memory.add(files, FACT, "未授权", by),
               lambda: consent.choose(files, next(iter(consent.TOPICS)), True, by, "测试"),
               lambda: lh.app._patch(d, "ignored", {"status": "cancelled"})):
        with pytest.raises(Conflict, match="revoked"):
            op()
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", FACT)


def test_undo_rechecks_device_and_current_permissions(lh, env):
    d = lh.client().device_id
    reminder, item = issue(lh, d, create(), remember())
    rid, mid = reminder["id"], item["id"]
    renamed, = issue(lh, d, dict(tool="rename", target=rid, version=head(lh, rid)["seq"], text="新标题"))
    with env.pool.connection() as conn:
        seq = memory.head(conn, FACT, mid)["seq"]
    issue(lh, d, dict(tool="forget", target=mid, version=seq))
    cid = lh.scalar("SELECT ext_id FROM records WHERE kind=%s AND payload->>'memory_id'=%s", CORRECTION, mid)
    issue(lh, d, remember("合成策略", kind="ban", deny=["rename", "remember"]))
    for why in ("forbidden", "revoked"):
        if why == "revoked":
            revoke(env, d)
        for key in [renamed["correction"], cid]:
            with pytest.raises(Conflict, match=why):
                correct.undo(lh.app, key, d)
    assert head(lh, rid)["payload"]["text"] == "新标题"
    with env.pool.connection() as conn:
        assert memory.head(conn, FACT, mid)["status"] == "removed"


@pytest.mark.parametrize("reason", ["heartbeat", "followup", "learn"])
def test_proactive_commit_rechecks_explicit_limits(lh, reason):
    d = lh.client().device_id
    issue(lh, d, remember(kind="ban", rule={"kind": "daily", "n": 0}))
    with pytest.raises(Conflict, match="forbidden"):
        lh.app.say(INBOX, reason, "示例", "示例", since=None, seen=set(), push=False)
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", PROACTIVE)


def test_followup_scope_does_not_block_checklist(lh):
    d = lh.client().device_id
    issue(lh, d, remember(kind="ban", deny=["followup"]))
    with pytest.raises(Conflict, match="forbidden"):
        lh.app.say(INBOX, "followup", "示例", "示例", since=None, seen=set(), push=False)
    lh.app.say(INBOX, "heartbeat", "示例", "示例", since=None, seen=set(), push=False)
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", PROACTIVE) == 1


def test_explicit_window_is_rechecked_even_on_manual_beat(lh, monkeypatch):
    device = lh.client().device_id
    now = lh.app.now().replace(hour=8)
    monkeypatch.setattr(lh.app, "now", lambda: now)
    issue(lh, device, remember(kind="ban", rule={"kind": "hours", "start": 9, "end": 21}))
    with pytest.raises(Conflict, match="forbidden"):
        lh.app.say(INBOX, "heartbeat", "示例", "示例", since=None, seen=set(), push=False)
    with pytest.raises(Conflict, match="invalid_rule"):
        issue(lh, device, remember("空时间窗口", kind="ban", rule={"kind": "hours", "start": 7, "end": 7}))
