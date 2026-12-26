"""Replay the same signed writes across decisions, including a retained private copy."""
import json

import pytest
from privacy_decision import LOCAL, ORDINARY, PAUSE
from test_secretary import HUSH, lh
from test_secretary_memory import ask, fact, heads, picks_all_facts, say

from local_helper.secretary import consent, memory


def remember_copy(lh, c, line, verdict):
    """The signed request is ordinary. The second assessment concerns the generated line."""
    lh.local.answers[HUSH] = lambda prompt: verdict if line in prompt else ORDINARY
    say(lh, c, "保存这份合成记录", [fact(line, "其他")])
    assert any(line in prompt for prompt in lh.local.asked(HUSH))
    lh.local.answers[HUSH] = ORDINARY


@pytest.mark.parametrize("line", ["公开样卡采用浅蓝底", "折页样卡采用浅蓝底"])
@pytest.mark.parametrize("verdict,private", [(ORDINARY, False), (LOCAL, True)], ids=["ordinary", "local"])
def test_existing_outbound_filter(lh, env, line, verdict, private):
    c = lh.client()
    remember_copy(lh, c, line, verdict)
    row, = heads(env).values()
    with env.pool.connection() as conn:
        candidates = {e["id"] for group in memory.for_turn(conn) for e in group}
    lh.local.prepare = picks_all_facts
    before = len(lh.cloud.bodies)
    ask(lh, c, "样卡是什么颜色？")
    sent = json.dumps(lh.cloud.bodies[before:], ensure_ascii=False)
    assert row["hush"] is private
    assert len(lh.cloud.bodies) == before + 1
    if private:
        assert not candidates and line not in sent
    else:
        assert candidates == {row["id"]} and line in sent


@pytest.mark.parametrize("path", ["agent", "app"])
def test_existing_filter_on_rerecord(lh, env, path):
    c = lh.client()
    c.set_consent("health", True)
    with env.pool.connection() as conn:
        before = consent.now(conn)
    line = "公开样卡采用浅蓝底"
    # Even a pause decision on a generated copy cannot rewrite the signed user's grants.
    remember_copy(lh, c, line, PAUSE)
    row, = heads(env).values()
    assert row["hush"] is True
    assert c.rewrite(row["id"], None, line)["status"] == "removed"
    if path == "agent":
        say(lh, c, "重新保存合成记录", [fact(line, "其他")])
    else:
        c.remember("fact", line)
        memory.heed(lh.app.memory_files(), lh.app.assistant)
    restored, = [e for e in heads(env).values() if e["status"] == "active"]
    assert row["id"] != restored["id"] and restored["hush"] is True
    with env.pool.connection() as conn:
        assert memory.for_turn(conn) == ([], [])
        assert consent.now(conn) == before
    lh.local.prepare = picks_all_facts
    start = len(lh.cloud.bodies)
    ask(lh, c, "样卡是什么颜色？")
    assert len(lh.cloud.bodies) == start + 1
    assert line not in json.dumps(lh.cloud.bodies[start:], ensure_ascii=False)
