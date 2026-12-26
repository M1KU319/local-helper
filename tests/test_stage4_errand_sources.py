"""Hosted errand callbacks → synthetic ledger → disclosure policy. No browser or live model."""

import json

import pytest
from privacy_decision import LOCAL, ORDINARY
from test_errand import Model, Run, empty, inbox  # noqa: F401
from test_errand_check import GOOD, URL, answers, opened
from test_secretary import HUSH, lh  # noqa: F401

from local_helper.secretary import consent, memory


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "2026-12-20-103012"
    folder.mkdir()
    host = Run(folder, f"查看 {URL}", target=URL)
    host.env["LOCAL_HELPER_AGY"] = "/bin/false"
    return host


def store(lh, c, text, *, private=False, kind="fact", old=None):
    lh.local.answers[HUSH] = LOCAL if private else ORDINARY
    row = c.rewrite(old["id"], text, old["line"]) if old else c.remember(kind, text)

    def ready():
        with lh.env.pool.connection() as conn:
            return next((x for x in memory.active(conn) if x["id"] == row["id"] and x["line"] == text
                         and x["values"] is not None and x["hush"] is not None), None)

    active = lh.wait(ready)
    assert active["hush"] is private
    visible = next(x for x in c.memory() if x["id"] == row["id"])
    assert version(visible) == version(active)
    return visible


def version(row):
    return [row[k] for k in ("id", "created_ms", "changed_ms")]


def read(run, *items, result="ok"):
    habits = bool(items and items[0]["kind"] == "habit")
    tool = "mcp__local-helper__" + ("my_habits" if habits else "about_me")
    ident = f"q{len(run.rows('gate.jsonl'))}"
    assert not run.hook("PreToolUse", tool_name=tool, tool_input={}, tool_use_id=ident)
    if result == "missing":
        return
    if result == "failed":
        run.hook("PostToolUseFailure", tool_name=tool, tool_input={}, tool_use_id=ident, error="timeout")
        return
    data = json.dumps({"habits" if habits else "facts": list(items)}) if result == "ok" else result
    run.post(tool, {}, ident, data)


def trace(lh, run, records):
    assert records
    lh.env.w.upload(records)
    with lh.env.pool.connection() as conn:
        sources = consent._quoted(conn, run.d.name)
        return sources, consent.carried(conn, {"article": sources})["article"]


def generated(run):
    return [r for r in run.rows("ledger.jsonl") if r["kind"] in ("errand.step", "errand.ask", "errand.verdict")]


@pytest.mark.parametrize("access", ["none", "public", "private"])
def test_only_actual_delivery_controls_disclosure(lh, run, access):
    c = lh.client()
    secret = store(lh, c, "展台帷幕的备选颜色是丁香紫", private=True)
    public = store(lh, c, "用英制单位标明尺寸", kind="habit")
    requested = {"none": [], "public": [public], "private": [secret]}[access]
    for item in requested:
        read(run, item)
    opened(run)
    # Verbatim overlap without a read and a private read without overlap are independent controls.
    question = secret["line"] if not requested else "这两种材料的强度差异怎样测量"
    assert run.pre("ask_expert", {"question": question})[0] == "allow"
    Model.answer = answers(GOOD)
    run.hook("Stop")
    rows = generated(run)
    assert {r["kind"] for r in rows} == {"errand.step", "errand.ask", "errand.verdict"}
    sources, classes = trace(lh, run, rows)
    assert classes == (None if access == "private" else []), sources
    assert {s.t for s in sources if isinstance(s, consent.Used)} == {str(x["changed_ms"]) for x in requested}
    assert all(r["payload"]["memory_reads"] == [version(x) for x in requested] for r in rows)
    assert not lh.cloud.calls


def test_deliveries_are_unique_per_version_and_not_retroactive(lh, run):
    c = lh.client()
    old = store(lh, c, "登记时选东侧入口")
    rule = store(lh, c, "确认表格采用公制", kind="habit")
    read(run, rule)
    read(run, old)
    read(run, old)
    opened(run)
    first = generated(run)
    new = store(lh, c, "登记时选北侧入口", private=True, old=old)
    assert new["id"] == old["id"] and new["changed_ms"] > old["changed_ms"]
    read(run, new)
    read(run, new)
    opened(run)
    rows = generated(run)
    assert len(rows) > len(first) > 0
    assert all(x["payload"]["memory_reads"] == sorted(map(version, [old, rule])) for x in first)
    assert all(x["payload"]["memory_reads"] == sorted(map(version, [old, new, rule])) for x in rows[len(first):])
    sources, classes = trace(lh, run, rows)
    assert classes is None and consent.UNCLEAR not in sources and consent.LOST not in sources
    assert {x.t for x in sources if isinstance(x, consent.Used)} == {str(x["changed_ms"]) for x in [old, new, rule]}


@pytest.mark.parametrize("result", ["missing", "failed", "not-json", '{"habits":[]}',
                                     '{"facts":[{"id":"f1","line":"x","created_ms":true,"changed_ms":1}]}'])
def test_unverified_callback_stays_local_even_after_a_valid_empty_read(lh, run, result):
    read(run, result=result)
    read(run)
    opened(run)
    rows = generated(run)
    sources, classes = trace(lh, run, rows)
    assert sources == {consent.UNCLEAR} and classes is None
    assert all(r["payload"]["memory_reads"] is None for r in rows)


@pytest.mark.parametrize("missing", ["created_ms", "changed_ms"])
def test_same_id_does_not_rescue_a_missing_version(lh, run, missing):
    row = store(lh, lh.client(), "登记日期为季度第二天")
    read(run, {**row, missing: row[missing] + 1})
    opened(run)
    sources, classes = trace(lh, run, generated(run))
    assert sources == {consent.LOST} and classes is None


@pytest.mark.parametrize("actual", [False, True])
def test_agent_cannot_add_or_drop_host_memory_dependencies(lh, run, actual):
    private = store(lh, lh.client(), "档案放在蓝色封套", private=True)
    if actual:
        read(run, private)
    else:
        read(run)
    forged = [] if actual else [version(private)]
    # Unsolicited host callbacks have no corresponding tool call. Extra parameters are never grants.
    run.post("mcp__local-helper__about_me", {}, "invented", json.dumps({"facts": [] if actual else [private]}))
    assert run.pre("open", {"url": URL, "memory_reads": forged})[0] == "deny"
    rows = generated(run)
    assert rows and all(r["payload"]["memory_reads"] == ([version(private)] if actual else []) for r in rows)
    sources, classes = trace(lh, run, rows)
    assert classes == (None if actual else [])
    assert bool(sources) is actual


@pytest.mark.parametrize("kind", ["errand.step", "errand.ask", "errand.verdict"])
def test_old_generated_record_without_a_receipt_remains_local(lh, run, kind):
    opened(run)
    assert run.pre("ask_expert", {"question": "如何校验表格尺寸"})[0] == "allow"
    Model.answer = answers(GOOD)
    run.hook("Stop")
    rows = generated(run)
    next(r for r in rows if r["kind"] == kind)["payload"].pop("memory_reads", None)
    sources, classes = trace(lh, run, rows)
    assert sources == {consent.UNCLEAR} and classes is None


def test_explicit_fill_citation_is_independent_of_the_read_receipt(lh, run):
    item = store(lh, lh.client(), "花纹选密纹", private=True)
    read(run, item)
    run.put("e1", "textbox", "图案", policy=item["id"])
    run.filled("e1", "密纹", "about_me", item["id"])
    rows = generated(run)
    assert rows and all(r["payload"]["cites"][0]["id"] == item["id"] for r in rows)
    for row in rows:
        assert row["payload"]["memory_reads"] == [version(item)]
        row["payload"]["memory_reads"] = []  # An incomplete import cannot remove a direct citation.
    sources, classes = trace(lh, run, rows)
    assert classes is None and consent.UNCLEAR not in sources and consent.LOST not in sources
    assert any(isinstance(s, consent.Used) and s.t == str(item["changed_ms"]) for s in sources)
