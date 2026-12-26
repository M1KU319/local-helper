"""Compare an existing conservative outbound filter with an unrelated, neutral fact."""
import json

import pytest
from test_secretary import lh
from test_secretary_memory import ask, fact, heads, picks_all_facts, say

from local_helper import sensitive
from local_helper.secretary import memory


@pytest.mark.parametrize("line", ["公开样卡采用浅蓝底", "折页样卡采用浅蓝底"])
def test_existing_outbound_filter(lh, env, monkeypatch, line):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *args: False)
    say(lh, c, "保存这份合成记录", [fact(line, "其他")])
    row, = heads(env).values()
    with env.pool.connection() as conn:
        candidates = {e["id"] for group in memory.for_turn(conn) for e in group}
    lh.local.prepare = picks_all_facts
    before = len(lh.cloud.bodies)
    ask(lh, c, "样卡是什么颜色？")
    sent = json.dumps(lh.cloud.bodies[before:], ensure_ascii=False)
    assert row["hush"] is False
    assert len(lh.cloud.bodies) == before + 1
    if line == "公开样卡采用浅蓝底":
        assert sensitive.says_out(line) and candidates == set() and line not in sent
    else:
        assert not sensitive.says_out(line) and candidates == {row["id"]} and line in sent


@pytest.mark.parametrize("path", ["agent", "app"])
def test_existing_filter_on_rerecord(lh, env, monkeypatch, path):
    # Only the simulated privacy decision is loose. The host filter remains active.
    monkeypatch.setattr(sensitive, "hush", lambda *args: False)
    c = lh.client()
    line = "公开样卡采用浅蓝底"
    say(lh, c, "保存这份合成记录", [fact(line, "其他")])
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
