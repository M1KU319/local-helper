"""Signed action, search, local answer and publication. Only aggregate synthetic measurements leave the fixture."""
import json
import os
from pathlib import Path
from threading import Event

import httpx
import pytest

from decision_fixture import call, terminal
from test_agent_kernel import ZONE, commit, create, head, plan, uid
from test_secretary import LOCAL_ANSWER, lh
from test_stage4_budget import read, record, rename
from test_stage4_retrieval import policy, small
from local_helper.secretary import reminders as reminder_ops
from local_helper import query, rendering
from local_helper.secretary import REMINDER, corrections, kernel, ledger
from local_helper.secretary.client import follow


def probe(monkeypatch):
    calls, pending, reads, writes, searches, expanded = [], {}, [], [], [], []
    meter, send = rendering.measure, httpx.Client.send
    select, edit, search, reminders = kernel.query, reminder_ops.change, query.search, corrections.reminders

    def measure(request, *args, **kwargs):
        budget = meter(request, *args, **kwargs)
        call = dict(task=request.task, **budget)
        calls.append(call)
        pending[request.prompt] = (request, call)
        return budget

    def transfer(self, request, *args, **kwargs):
        if request.url.path.endswith("/chat/completions"):
            data = json.loads(request.content)
            prompt = data["messages"][-1]["content"][-1]["text"]
            if prompt in pending:
                req, call = pending.pop(prompt)
                call["wire_reserve"] = data["max_tokens"]
                assert call["wire_reserve"] == call["reserve"] >= req.tokens
                assert data["response_format"]["json_schema"]["schema"] == req.schema
                assert data["messages"][0]["content"] == req.system
                call["wire_bytes"] = len(request.content)
        return send(self, request, *args, **kwargs)

    def page(app, run, snap, request):
        result, observe = select(app, run, snap, request)
        reads.append(len(result["items"]))
        return result, observe

    def change(action, *args):
        writes.append(action.target)
        return edit(action, *args)

    def lookup(conn, embedder, keyword, **kwargs):
        searches.append(keyword)
        return search(conn, embedder, keyword, **kwargs)

    def fetch(*args, **kwargs):
        rows = reminders(*args, **kwargs)
        expanded.append(len(rows))
        return rows

    monkeypatch.setattr(corrections, "reminders", fetch)
    monkeypatch.setattr(rendering, "measure", measure)
    monkeypatch.setattr(httpx.Client, "send", transfer)
    monkeypatch.setattr(kernel, "query", page)
    monkeypatch.setattr(reminder_ops, "change", change)
    monkeypatch.setattr(query, "search", lookup)
    return calls, reads, writes, searches, expanded


def test_signed_supplement_scale(lh, monkeypatch):
    c, ids, labels, report = lh.client(), [], [], []
    lh.app.cloud = None
    lh.local.keywords = ["冰原回廊"]
    calls, reads, writes, searches, expanded = probe(monkeypatch)
    # The signed stream ends before the background follow-up finishes. Capture
    # its full budget in the same trial and never count it in the next trial.
    finished, after = Event(), lh.app.after

    def observe_after(*args, **kwargs):
        result = after(*args, **kwargs)
        if result:
            finished.set()
        return result

    monkeypatch.setattr(lh.app, "after", observe_after)
    for count, pos, mode in ((1, 0, "first"), (200, 199, "last"), (300, 150, "middle"), (640, 0, "history")):
        for first in range(len(ids), count, 100):
            batch = [f"合成日程第{i:04d}项" for i in range(first, min(count, first+100))]
            effects = commit(lh, small(lh, c.device_id), plan(*map(create, batch))).evidence["effects"]
            ids.extend(x["id"] for x in effects)
            labels.extend(batch)
        assert len(ids) == count
        for captured in calls, reads, writes, searches, expanded:
            captured.clear()
        target, before = ids[pos], head(lh, ids[pos])
        title = f"已核对第{pos+1}项（批次{count}）"
        labels[pos] = title
        seen, numbered = [], []

        def choose(prompt):
            view = json.loads(prompt.splitlines()[-1])["input"]
            assert view["catalog"]["reminders"] == count
            page = view.get("page")
            if mode == "history" and not page:
                return read(versions=True, status="all", contains="合成日程第0000项")
            if mode == "middle":
                if page:
                    seen.extend(page["items"])
                if len(seen) <= pos:
                    return read(limit=55, order="created", direction="asc", cursor=page["next"] if page else None)
                if len(page["items"]) > 1:
                    return read(ids=[seen[pos]["id"]])
            if not page and not view["reminders"]:
                return read(limit=1, order="created", direction="desc" if mode == "last" else "asc")
            row, = page["items"] if page else view["reminders"]
            if mode == "history" and not row["current"]:
                return read(ids=[row["id"]])
            return dict(rename(row, title), supplement=True)

        def answer(prompt):
            matches = []
            for line in prompt.splitlines():
                num, _, body = line.partition(". ")
                if num.isdecimal() and title in body:
                    matches.append(int(num))
            numbered.extend(matches)
            return dict(list=matches, points=[], open=[], answer="附加核对已见目标。" if matches else "缺少目标。")

        lh.local.plan, lh.local.answers[LOCAL_ANSWER] = choose, answer
        question = ("核对最初叫合成日程第0000项的那条" if mode == "history" else f"核对按创建顺序第{pos+1}项")
        conv = uid()
        start = len(lh.local.moves)
        finished.clear()
        result = follow(c.send(conv, uid(), question+"，改名加核对标记，另请列出这一项。", ZONE))
        assert result["end"]["type"] == "done", result["end"]
        assert finished.wait(30), "the signed turn did not finish its actual follow-up"
        audit, saved = record(lh, conv), head(lh, target)
        with lh.env.pool.connection() as conn:
            turn = ledger.answered(conn, conv, 1)["payload"]
        sequence = [m["task"] for m in calls]
        assert len(sequence) == len(lh.local.prompts)
        # Each capability, including search, is now independently chosen by
        # the caller. The final answer is requested after the local commit.
        moves = lh.local.moves[start:]
        assert sequence.count("decide") == len(moves) == len(reads) + 4
        assert [e["raw"] for e in audit["found"]] == moves[:-3]
        assert moves[-3:] == [
            call("personal.search", {"keywords": ["冰原回廊"], "from": None, "to": None, "delivery": "answer"}),
            call("history.explain", {}), terminal()]
        assert [s["name"] for s in turn["steps"]] == [m["name"] for m in moves[:-1]]
        assert [e["result"]["code"] for e in turn["retrieval"]] == ["ok"]
        assert sequence.count("answer") == sequence.count("supplement") == 1
        assert all(m["size"] <= m["limit"] and m["input_tokens"] + m["wire_reserve"] <= m["token_limit"]
                   and m["wire_bytes"] > m["size"] for m in calls)
        assert "冰原回廊" in searches and not lh.cloud.bodies and turn["answered_by"] == "local"
        assert writes == [target] and saved["seq"] > before["seq"] and saved["payload"]["text"] == title
        assert audit["found"][-1]["raw"]["args"]["actions"][0]["target"] == target
        assert audit["outcome"]["items"] == [dict(tool="rename", id=target, status="executed")]
        assert audit["result"]["code"] == "ok"
        assert mode != "history" or reads == [1, 1]
        assert turn["supplement_review"]["published"] and len(numbered) == 1 and turn["listed"] == [target]
        text = result["text"]
        assert text == result["end"]["message"]["text"] == turn["answer"]
        assert all(value in text for value in (target, title, "附加核对已见目标。"))
        assert not any(label in text for i, label in enumerate(labels) if i != pos)
        refs = [e["seq"] for e in turn["found"] if e["kind"] == REMINDER]
        assert saved["seq"] in refs
        prompt, = lh.local.asked(LOCAL_ANSWER)
        unrelated = sum(label in prompt for i, label in enumerate(labels) if i != pos)
        lh.local.prompts.clear()
        report.append(dict(count=count, mode=mode, position=pos+1, pages=reads.copy(),
                           writes=len(writes), searches=len(searches),
                           stored=True, shown=True, expanded=expanded.copy(), reminder_refs=len(refs),
                           unrelated=unrelated, stages=calls.copy()))
    if dest := os.environ.get("LH_PIPELINE_REPORT"):
        Path(dest).write_text(json.dumps(report, indent=2)+"\n")
    assert [(r["count"], r["unrelated"]) for r in report if r["unrelated"]] == []
    assert all(r["reminder_refs"] == 1 and r["expanded"] == [1] for r in report)
    assert all(m["reserve"] == m["wire_reserve"] for r in report for m in r["stages"])


@pytest.mark.parametrize("case", ["miss", "hit", "vector"])
def test_search_expands_only_index_hits(lh, monkeypatch, request, case):
    c, conv = lh.client(), uid()
    lh.app.cloud = None
    policy(lh, context_mode="catalog")
    vector, hit = case == "vector", case != "miss"
    labels = ["玻璃吹制", "桐木调音", "桑园札记", "船帆缝制"]
    if vector:
        # Nearest-neighbour search on only four records would return the whole index.
        labels += [f"合成图版{i:04d}" for i in range(76)]
    else:
        monkeypatch.setattr(lh.app.ctx, "embedder", None)
    effects = commit(lh, small(lh, c.device_id), plan(*map(create, labels))).evidence["effects"]
    lh.env.project()
    target = head(lh, effects[1]["id"])
    _, reads, writes, searches, expanded = probe(monkeypatch)
    keyword = labels[1] if hit else "冰原回廊"
    lh.local.keywords = [keyword]
    lh.local.plan = plan().model_dump()
    result = follow(c.send(conv, uid(), "查阅有关记录", ZONE))
    assert result["end"]["type"] == "done" and not lh.cloud.bodies
    assert not reads and not writes and keyword in searches
    prompt, = lh.local.asked(LOCAL_ANSWER)
    with lh.env.pool.connection() as conn:
        turn = ledger.answered(conn, conv, 1)["payload"]
    refs = {e["seq"] for e in turn["found"] if e["kind"] == REMINDER}
    assert ("还没到点：" + labels[1] in prompt) == hit
    request.node.user_properties.append(("expanded", json.dumps(expanded)))
    if vector:
        n, = expanded
        assert 1 < n < len(labels)
        assert target["seq"] in refs and len(refs) <= n
        assert sum(s in prompt for s in labels) <= n
    else:
        assert expanded == ([1] if hit else [])
        assert refs == ({target["seq"]} if hit else set())
        assert [s for s in labels if s in turn["local_materials"]] == ([labels[1]] if hit else [])
        assert all(s not in prompt for s in labels if s != labels[1])
