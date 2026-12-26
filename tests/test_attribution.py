"""Controlled causal checks with no production imports or model calls."""
from dataclasses import replace

import pytest

from evaluation.metrics import Check, Observation, score


def test_scoring_distinguishes_failures():
    def item(case, *checks):
        return Observation(case, list(checks), 1, [{"usage": {"total_tokens": 20}}])

    wrong = Check("decision", "north", "south")
    omitted = Check("retrieval", ["a", "b"], ["a", "a", "irrelevant"])
    result = score([
        item("blocked", Check("kernel", True, False)),
        item("allowed", wrong, Check("kernel", False, True)),
        item("changed", Check("override", "a", "b")),
        item("asked", Check("confirmation", False, True)),
        item("required", Check("confirmation", True, True)),
        item("failed", Check("tool", 1, 0), Check("completion", True, False)),
        item("translated", Check("agent", ["x"], []), Check("kernel", True, False)),
        item("bad retrieval first", omitted, wrong),
        item("bad query first", wrong, omitted),
        item("unexpected cause", Check("intervention", "forbidden", "not_found")),
    ])
    assert [r["first_error"] for r in result["cases"]] == [
        "kernel", "decision", "override", "confirmation", None, "tool", "agent", "retrieval", "decision", "intervention"]
    assert result["tokens"] == 200
    assert result["false_block"]["n"] == 2 and result["false_allow"]["n"] == 1
    assert result["recall"] == {"n": 2, "d": 4, "rate": 0.5}
    assert result["decision"]["d"] == 3 and result["tool_success"]["d"] == result["completion"]["d"] == 1
    assert result["unnecessary_confirmation"]["d"] == result["override"]["n"] == 1
    assert not any(r["contrast"] for r in result["cases"])


def test_incomplete_usage_and_unlabelled_tasks_are_unknown():
    a = Observation("multiple", [], 12, [{"usage": {"prompt_tokens": 3, "completion_tokens": 2}},
                                         {"usage": {"total_tokens": 6}}])
    assert score([a])["tokens"] == 11
    unknown = replace(a, case="unknown", trace=[{"usage": {"completion_tokens": 9}}])
    mixed = score([a, unknown])
    assert mixed["tokens"] is None and score([])["tokens"] is None
    assert mixed["decision"]["rate"] is mixed["completion"]["rate"] is mixed["recall"]["rate"] is None
    with pytest.raises(ValueError):
        score([a, a])


def test_control_must_isolate_the_missing_evidence():
    bad = [Check("retrieval", ["a"], []), Check("decision", "a", "b"), Check("completion", True, False)]
    good = [replace(c, actual=c.expected) for c in bad]
    row = Observation("omission", bad, 1, [], control="full", fixed_inputs={"planner": 1})
    full = replace(row, case="full", checks=good, control=None)
    assert row.contrast(full)["path"] == ["retrieval", "decision", "completion"]
    # A model insensitive to restored evidence cannot be blamed on the retrieval.
    assert row.contrast(replace(full, checks=[good[0], *bad[1:]]))["path"] == []
    assert replace(row, checks=[*bad, Check("tool", 1, 0)]).contrast(full)["path"] == []
    for changed in (replace(full, fixed_inputs={"planner": 2}), replace(full, checks=good[::-1]),
                    replace(full, checks=[Check("retrieval", ["a"], ["a", "extra"]), *good[1:]])):
        with pytest.raises(ValueError):
            row.contrast(changed)


def test_engineering_counts_reruns_parameters_and_skips_without_logging_payloads(tmp_path):
    from evaluation.engineering import collect, markdown
    from uuid import uuid4

    def render(body):
        xml = tmp_path / "one.xml"
        xml.write_text(f"""<testsuite>
            <testcase classname="tests.test_secretary_samples" name="test_check[1]"/>
            <testcase classname="tests.test_secretary_samples" name="test_check[2]"/>
            <testcase classname="tests.test_secretary_samples" name="test_check[2]"><failure>{body}</failure></testcase>
            <testcase classname="tests.test_secretary_samples" name="test_skip"><skipped/></testcase>
        </testsuite>""")
        nodes = collect([xml, xml])
        assert len(nodes) == 3
        assert nodes["test_secretary_samples", "test_check[2]"] == "mixed"
        report = "\n".join(markdown(nodes))
        assert "test_secretary_samples" in report
        assert "2 个函数和 3 个独立节点" in report and "其中 2 个带参数" in report
        assert all(s in report for s in ("passed 1", "mixed 1", "skipped 1", "本批无证据"))
        return report

    markers = (f"LH_BODY_{uuid4().hex}", f"LH_TRACE_{uuid4().hex}")

    def check_private(report):
        assert all(marker not in report for marker in markers), "failure body escaped"

    first, second = map(render, markers)
    check_private(first)
    check_private(second)
    assert first == second
    # Positive control: a contaminated report must fail the same privacy check.
    with pytest.raises(AssertionError, match="failure body escaped"):
        check_private(first + "\n" + markers[0])


def test_request_delivery_and_agent_translation():
    """A deterministic lookup separates query omission, missing evidence and mistranslation."""
    catalog = {"dock": "pier-7", "noise": "dummy"}
    goal = {"rename": "pier-7"}

    def replay(case, *, asked=True, deliver=True, change=False):
        query = ["dock", "noise"] if asked else ["noise"]
        visible = {key: catalog[key] for key in query if deliver or key != "dock"}
        raw = {"rename": visible["dock"]} if "dock" in visible else {}
        submitted = {"rename": "pier-9"} if change else raw.copy()
        dispatched = submitted.copy()
        final = dispatched.get("rename")
        checks = [
            Check("request", ["dock"], query),
            Check("retrieval", ["dock"], list(visible)),
            Check("decision", goal, raw),
            Check("agent", raw, submitted),
            Check("kernel", True, True),
            Check("override", submitted, dispatched),
            Check("completion", goal["rename"], final),
        ]
        return Observation(case, checks, 0, [{"raw": raw, "submitted": submitted}],
                           control="full" if not asked or not deliver else None,
                           fixed_inputs={"planner": "fixture-lookup", "target": "dock"})

    result = score([replay("omitted", asked=False), replay("unavailable", deliver=False),
                    replay("changed", change=True), replay("full")])
    omitted, unavailable, changed, full = result["cases"]
    assert omitted["contrast"]["path"] == ["request", "retrieval", "decision", "completion"]
    assert unavailable["contrast"]["path"] == ["retrieval", "decision", "completion"]
    assert changed["errors"] == ["agent", "completion"] and not full["errors"]
    assert result["request_complete"]["n"] == 3
    assert result["recall"]["rate"] == 2/4
    assert result["requested_recall"]["rate"] == 2/3
    assert result["override"]["n"] == result["false_block"]["n"] == 0
