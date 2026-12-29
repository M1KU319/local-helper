"""Offline replay of gateway selection. All records and connections are synthetic."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from local_helper import gateway as gw
from local_helper.secretary import rules

NOW = datetime(2026, 2, 12, 10, tzinfo=timezone.utc)


@pytest.fixture
def gateway(monkeypatch):
    g = object.__new__(gw.Gateway)
    g.pool, g.ctx = MagicMock(), SimpleNamespace(embedder=None)
    g.profile = SimpleNamespace(history=gw.HISTORY, retries=1, tokens={"prepare": 4096}, effort={"prepare":"none"}, answer_tokens=256, answer_effort="none")
    monkeypatch.setattr(gw.query, "rarity", lambda conn, weights: weights)
    monkeypatch.setattr(g, "_scope", lambda conn: None)              # permissions: test_authorization.py
    monkeypatch.setattr(g, "_uses", lambda found: None)
    return g


def record(kind, begin, end):
    return {"plan": {"from": begin.isoformat(), "to": end.isoformat(), "keywords": ["test"]},
            "found": [{"kind": kind, "seq": 30, "t": NOW.isoformat(), "n": 1}], "found_total": 1, "missing": []}


def test_open_preserves_requested_subinterval(gateway, monkeypatch):
    lo, hi = NOW + timedelta(minutes=7), NOW + timedelta(minutes=14)
    rec = record(gw.HOUR, lo, hi)
    gather = MagicMock(return_value=("ok", [{"kind": gw.MESSAGE, "seq": 31, "t": lo.isoformat(), "n": 2}]))
    monkeypatch.setattr(gw, "gather", gather)
    assert gateway.open("test", NOW, rec, [1], "chat") == "ok"
    assert gather.call_args.args[3] == {"from": lo, "to": hi, "keywords": ["test"]}
    assert rec["opened"] == [1] and rec["found_total"] == 2


def test_open_outside_range_reports_evidence(gateway, monkeypatch):
    rec = record(gw.HOUR, NOW + timedelta(hours=1), NOW + timedelta(hours=2))
    gather = MagicMock()
    monkeypatch.setattr(gw, "gather", gather)
    assert gateway.open("test", NOW, rec, [1, 9], "chat") == "[1] out_of_range\n[9] not_found"
    gather.assert_not_called()
    assert "opened" not in rec and rec["found_total"] == 1


def test_close_message_with_same_id_cannot_replace_version(gateway, monkeypatch):
    rec = record(gw.MESSAGE, NOW, NOW + timedelta(hours=1))
    doc = dict(seq=30, source_id="a", ext_id="shared", t_event=NOW, title="", body="old")
    gateway.pool.connection.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [doc]
    monkeypatch.setattr(gw, "_near", lambda *args: [{**doc, "seq": 31, "body": "other version"}])
    assert gateway.open("test", NOW, rec, [1], "chat") == "[1] unavailable"
    assert "opened" not in rec and rec["found_total"] == 1


def test_external_id_is_scoped_by_source(monkeypatch):
    hits = [dict(source=s, seq=i, kind=gw.MESSAGE, ext_id="shared", t_event=NOW, snippet=s) for i, s in enumerate(("alpha", "beta"), 1)]

    def near(conn, source, ext_id, at):
        return [dict(seq=1 if source == "alpha" else 2, ext_id=ext_id, title="", body=source, t_event=at)]

    monkeypatch.setattr(gw, "_near", near)
    grouped = gw._talks(None, hits, {}, NOW)
    assert {k: v[2][0]["seq"] for k, v in grouped.items()} == {("alpha", "shared"): 1, ("beta", "shared"): 2}


@pytest.mark.parametrize("history,expected", [(0, 0), (1, 1), (gw.HISTORY + 3, gw.HISTORY)])
def test_planner_history_respects_consent_coverage(gateway, env, history, expected):
    from test_gateway import grant

    gateway.profile.history = history
    rows = [dict(status="done", conversation="chat", turn=i, answered_by="cloud", sensitive={"found": []})
            for i in range(1, 2 * gw.HISTORY + 1)]
    rows[-1]["sensitive"]["found"] = ["health"]
    here = ("chat", len(rows) + 1)
    window = rows[-expected:] if expected else []

    grant(env, "health", True)
    with env.pool.connection() as conn:
        assert gateway._asked_before(conn, rows, rows, here) == window
        private = [*rows[:-1], dict(rows[-1], stay="now")]
        assert gateway._asked_before(conn, private, private, here) == window[:-1]
        assert gateway._asked_before(conn, rows, [], here) == []         # nothing that used a source the cloud may not have

    # Revocation excludes that turn without backfilling from outside the covered window.
    grant(env, "health", False)
    with env.pool.connection() as conn:
        assert gateway._asked_before(conn, rows, rows, here) == window[:-1]


def test_cloud_memory_selection_does_not_grow_by_person(gateway, monkeypatch):
    facts = [
        {"id": "a", "line": "小甲出差", "values": [{"type": "人物", "value": "小甲"}]},
        {"id": "b", "line": "小甲是我妹妹", "values": [{"type": "人物", "value": "小甲", "who": "妹妹"}]},
    ]
    consent = MagicMock()
    consent.carried.return_value = {"a": [], "b": []}
    consent.shut.return_value = False
    monkeypatch.setattr(gw, "consent", consent)
    gateway._pick = MagicMock(return_value={"facts": ["a"], "materials": []})
    rec = dict(unread=[], found=[], local_materials="", seen=[], missing=[], history=[])
    prep, _ = gateway._rewrite("test", NOW, rec, None, [], facts, ("chat", 1), 1, None)
    assert prep["facts"] == ["a"]


@pytest.mark.parametrize("start,end,expected", [(22, 7, (22, 7)), (22, 22, None), (25, 7, None)])
def test_explicit_quiet_hours_keep_the_selected_range(start, end, expected):
    rule = rules.check({"kind": "hours", "start": start, "end": end})
    assert ((rule["start"], rule["end"]) if rule else None) == expected


DUE = [("a", "first", {}, "first line"), ("b", "second", {}, "second line")]


@pytest.mark.parametrize("bad", [0, 3, -1, True, "1"])
def test_listing_conflict_is_atomic(bad):
    rec = {"list": [2, bad, 1]}
    with pytest.raises(gw.Conflict) as exc:
        gw.listing(rec, DUE, "")
    assert exc.value.result == gw.Result("invalid_reference", {"field": "list", "positions": [2], "available": 2}, True)
    assert rec == {"list": [2, bad, 1]}


def test_listing_retry_only_selects_references(gateway):
    gateway.assistant = MagicMock()
    gateway.assistant.read.return_value = ({"list": [2, 1, 2]}, {"completion_tokens": 8})
    rec = {"list": [1, 19], "question": "show", "usage": {}}
    assert gateway._listing(rec, DUE, "answer", None) == "\n\n1. second line\n2. first line"
    assert rec["listed"] == rec["displayed"] == ["b", "a"]
    assert rec["selection_errors"][0]["raw"] == [1, 19]
    assert rec["usage"]["list_retry_1"]["completion_tokens"] == 8
    gateway.assistant.read.assert_called_once()
    assert set(gateway.assistant.read.call_args.args[2]["properties"]) == {"list"}
    assert "invalid_reference" in gateway.assistant.read.call_args.args[1]["feedback"]


def test_listing_without_retry_reports_failure_without_partial_output(gateway):
    gateway.assistant = MagicMock()
    gateway.profile.retries = 0
    rec = {"list": [2, 10], "displayed": ["a"]}
    msg = gateway._listing(rec, DUE, "", None)
    assert "编号无效" in msg and "second line" not in msg
    assert rec["displayed"] == ["a"] and "listed" not in rec
    assert rec["selection_errors"][0]["result"]["code"] == "invalid_reference"
    gateway.assistant.read.assert_not_called()


def test_listing_valid_uses_model_order_without_extra_call(gateway):
    gateway.assistant = MagicMock()
    rec = {"list": [2, 1, 2], "displayed": ["a"]}
    assert gateway._listing(rec, DUE, "", None) == "1. second line"
    assert rec["displayed"] == ["a", "b"] and rec["listed"] == ["b"]
    gateway.assistant.read.assert_not_called()


def prepared(ids, materials=()):
    return {"question": "query", "facts": ids, "materials": list(materials), "entities": []}


def test_fact_ids_require_visible_authority():
    with pytest.raises(gw.Conflict) as exc:
        gw.check_prepare(prepared(["f1", "f2"]), {"f1"})
    assert exc.value.result == gw.Result("invalid_reference", {"field": "facts", "positions": [2], "available": 1}, True)
    with pytest.raises(gw.Conflict):
        gw.check_prepare(prepared(["f1"]), None)
    assert gw.check_prepare(prepared(["f2", "f1"]), {"f1", "f2"})["facts"] == ["f2", "f1"]


def test_fact_retry_reuses_only_visible_input_and_discards_invalid_materials(gateway):
    gateway.assistant, gateway.sends = MagicMock(), True
    gateway.assistant.read.side_effect = [(prepared(["f1", "hidden text"], ["invented"]), {"completion_tokens": 4}),
                                      (prepared(["f1"]), {"completion_tokens": 7})]
    rec = dict(prompts={}, usage={}, local_materials="")
    result = gateway._pick("q", NOW, rec, gw._Clock(), "", [], [], [{"id": "f1", "line": "visible"}], None)
    assert result["facts"] == ["f1"] and result["materials"] == []
    assert "hidden text" not in str(rec) and "invented" not in str(rec)
    assert "invalid_reference" in str(gateway.assistant.read.call_args)
    assert "hidden text" not in str(gateway.assistant.read.call_args)
    assert rec["usage"]["prepare_rejected_1"]["completion_tokens"] == 4


def test_fact_retry_exhausted_cannot_continue_to_cloud(gateway):
    gateway.assistant, gateway.sends = MagicMock(), True
    gateway.assistant.read.return_value = (prepared(["f2"]), {})
    rec = dict(prompts={}, usage={}, local_materials="")
    with pytest.raises(gw.Refused, match="未发往云端"):
        gateway._pick("q", NOW, rec, gw._Clock(), "", [], [], [{"id": "f1", "line": "visible"}], None)
    assert gateway.assistant.read.call_count == 2
    assert "picked" not in rec and "rewritten" not in rec and "outgoing" not in rec
    assert len(rec["selection_errors"]) == 2


def test_failed_listing_retry_keeps_the_existing_answer(gateway):
    gateway.assistant = MagicMock()
    gateway.assistant.read.side_effect = gw.BadAnswer("private model error")
    rec = {"list": [9], "question": "show", "usage": {}}
    suffix = gateway._listing(rec, DUE, "answer", None)
    assert suffix.startswith("\n\n") and "编号无效" in suffix
    assert rec["selection_errors"][-1]["recovery_error"] == "BadAnswer"
    assert "private model error" not in str(rec)


def test_reference_diagnostics_follow_turn_deletion(gateway):
    gateway.assistant, gateway.sends = MagicMock(), True
    gateway.profile.retries = 0
    gateway.assistant.read.return_value = (prepared(["f1", "f9", "hidden text"]), {})
    rec = dict(turn=4, prompts={}, usage={}, local_materials="")
    with pytest.raises(gw.Refused):
        gateway._pick("q", NOW, rec, gw._Clock(), "", [], [], [{"id": "f1", "line": "visible"}], None)
    assert rec["selection_errors"][0]["raw"] == ["f1", "f9", None]
    assert "selection_errors" not in gw.scrub([rec], {4}, set())[0]


@pytest.mark.parametrize("value", ["f1", None, {"f1": True}])
def test_invalid_selection_container_is_not_coerced(value):
    with pytest.raises(gw.Conflict) as exc:
        gw.check_prepare(prepared(value), {"f1"})
    assert exc.value.result.evidence["expected"] == "array"
