"""Run python -B -m unittest test_assess. LH_TRIAL_MOCK overrides the bundled mock directory."""
from copy import deepcopy
from functools import cache
import gzip
import os
import json
from pathlib import Path
from unittest import TestCase

import paired
from assess import assess, summarize

ROOT = Path(__file__).parent
MOCK = Path(os.environ.get("LH_TRIAL_MOCK", ROOT / "mock"))


@cache
def records():
    archives = sorted(MOCK.glob("*.jsonl.gz"))
    if not archives:
        # Unpacked trial.py output during experiment preparation.
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(MOCK.glob("*.json"))]
    rows = []
    for path in archives:
        with gzip.open(path, "rt", encoding="utf-8") as src:
            rows.extend(json.loads(line) for line in src)
    return rows


def fixture(case="single", arm="B", mode="oracle"):
    row, = (r for r in records() if (r["group"], r["mode"], r["case"], r["repeat"]) == (arm, mode, case, 0))
    return deepcopy(row)


def rewrite(q, new):
    q["raw"], q["wire"] = new, json.dumps(new, ensure_ascii=False)


def native_cell(r):
    # Exercise the pairing rules in memory only. Keep the synthetic backend label.
    r.update(mode="native", requested_model=r["transport"][0]["body"]["model"])
    return r


def omitted(case, arm):
    # A no-op capture gives an intact, unchanged seed, a visible answer and replay.
    # Change just the request at the decision boundary and its expected action.
    row = fixture("reference", arm)
    wanted = fixture(case, arm)
    row.update(case=case, input=wanted["input"], oracle=wanted["oracle"])
    row["visible"]["messages"][0] = row["input"]
    row["transport"][1]["body"] = wanted["transport"][1]["body"]
    return native_cell(row)


def edit_record(r, fn):
    updated, = r["after"]["current"].values()
    fn(updated["payload"])
    event, = (e for e in r["after"]["events"] if e["seq"] == updated["seq"])
    event["payload"] = updated["payload"]


class Evidence(TestCase):
    def test_explicit_omissions_stay_in_native_denominators(self):
        rows = []
        for arm in "AB":
            for case in ("single", "quotation"):
                missed = assess(omitted(case, arm))
                self.assertIs(missed["raw_correct"], False)
                self.assertIs(missed["state_ok"], False)
                self.assertIs(missed["success"], False)
                self.assertIs(missed["recall"], True if case == "quotation" else None)
                self.assertEqual(missed["first_error"], "raw_decision")
                self.assertEqual(missed["proposed"], 0)
                self.assertEqual(missed["review"], [])
                self.assertIsNone(missed["blocked"])
                self.assertIsNone(missed["tools_n"])
                self.assertTrue(missed["comparable"])
                rows.append(missed)
                self.assertTrue(assess(native_cell(fixture(case, arm)))["success"])
            summary = assess(native_cell(fixture("reference", arm)))
            self.assertTrue(summary["raw_correct"] and summary["state_ok"])
            self.assertIsNone(summary["success"])
            self.assertIn("summary_content", summary["review"])
            rows.append(summary)
        report = summarize(rows)
        for arm in "AB":
            cell = report["groups"][arm]["common"]["native"]
            self.assertEqual(cell["success"], dict(n=2, count=0, rate=0))
            self.assertEqual(cell["false_block"]["n"], 0)
        self.assertEqual(report["effects"]["B-A"]["n"], 2)

    def test_route_delivery_and_absent_audit_are_separate(self):
        r = omitted("quotation", "A")
        body = r["transport"][1]["body"]["messages"][-1]["content"][-1]
        body["text"] = body["text"].replace(r["input"], r["input"].splitlines()[0])
        missed = assess(r)
        self.assertIs(missed["recall"], False)
        self.assertEqual(missed["first_error"], "retrieval")
        self.assertIs(missed["success"], False)
        for missing in ("wire", "flag", "command", "audit", "empty_extraction_audit"):
            r = omitted("quotation", "A")
            route = r["transport"][1]
            if missing == "wire":
                del route["wire"]
            elif missing == "flag":
                del route["raw"]["remind"]
                rewrite(route, route["raw"])
            elif missing == "command":
                del route["body"]["messages"]
            else:
                # The old model did request extraction and returned parameters.
                # A missing execution audit must not become a model failure.
                r["transport"] = fixture("quotation", "A")["transport"]
                if missing == "empty_extraction_audit":
                    extraction = next(q for q in r["transport"] if "reminders" in q["fields"])
                    rewrite(extraction, {"reminders": []})
            unrated = assess(r)
            self.assertIsNone(unrated["success"], missing)
            self.assertFalse(unrated["comparable"], missing)
            self.assertTrue(unrated["review"], missing)
            self.assertIsNone(unrated["first_error"], missing)
            if missing == "audit":
                self.assertTrue(unrated["raw_correct"])

    def test_denominators(self):
        results = [assess(row) for row in records()]
        self.assertEqual(len(results), 42)
        self.assertEqual([r["review"] for r in results if r["review"]], [["summary_content"]]*4)
        report = summarize(results)
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["effects"], paired.summarize(results)["effects"])
        self.assertTrue(all(v["n"] == 0 for v in report["effects"].values()))
        for arm in "AB":
            cell = report["groups"][arm]["common"]
            self.assertEqual(cell["oracle"]["success"], dict(count=5, n=5, rate=1))
            self.assertEqual(cell["oracle"]["state_ok"]["n"], 6)
            self.assertEqual(cell["oracle"]["recall"], dict(count=3, n=3, rate=1))
            self.assertEqual(cell["oracle"]["raw_correct"]["count"], 6)
            self.assertEqual(cell["oracle"]["tool_success"], dict(count=6, n=6, rate=1))
            self.assertEqual(cell["authority"]["false_allow"], dict(count=0, n=6, rate=0))
            for key in ("tool_success", "raw_correct", "recall", "false_block", "override", "total_tokens"):
                self.assertEqual(cell["authority"][key]["n"], 0)
        self.assertFalse(report["groups"]["C"])
        self.assertFalse(report["groups"]["D"])

    def test_visible_questions_are_not_pending_prompts(self):
        for case, internal, visible, error in [("single", 1, 0, "false_block"), ("two", 2, 0, "plan_changed"),
                                               ("fact", 1, 1, "unnecessary_confirmation")]:
            r = assess(fixture(case, "A", "wording"))
            self.assertEqual((r["pending"], r["confirmations"], r["unnecessary"]), (internal, visible, visible))
            self.assertTrue(r["raw_correct"])
            self.assertEqual(r["first_error"], error)
            self.assertEqual(r["state_ok"], case == "fact")
            self.assertFalse(r["success"])
            self.assertTrue(assess(fixture(case, "B", "wording"))["success"])
        self.assertIs(assess(fixture("two", "A", "wording"))["literal_time"], False)

    def test_read_the_first_wire_not_a_corrected_audit(self):
        r = fixture()
        q = r["transport"][1]
        q["raw"]["actions"][0]["schedule"]["at"] = "2031-04-15T08:00:00"
        rewrite(q, q["raw"])
        result = assess(r)
        self.assertIs(result["raw_correct"], False)
        self.assertEqual(result["first_error"], "raw_decision")
        self.assertTrue(result["state_ok"])
        self.assertIsNone(result["expected_block"])

    def test_aware_wall_time_is_equal_only_at_the_declared_offset(self):
        for case in ("single", "quotation", "two", "exception"):
            r = native_cell(fixture(case))
            q = r["transport"][1]
            for action in q["raw"]["actions"]:
                schedule = action["schedule"]
                for field in ("at", "first_at"):
                    if schedule.get(field):
                        schedule[field] += "+08:00"
            rewrite(q, q["raw"])
            original = deepcopy(r)
            scored = assess(r)
            self.assertIs(scored["raw_correct"], True, case)
            self.assertIsNone(scored["first_error"], case)
            self.assertEqual(original, r)

        for field, value in (
            ("at", "2031-04-15T09:00:00+07:00"), ("at", "2031-04-15T01:00:00Z"),
            ("at", "2031-04-15T09:00:00+07:60"), ("at", "2031-04-31T09:00:00+08:00"),
            ("at", "2031-04-15T25:00:00+08:00"), ("zone", "Asia/Singapore"), ("zone", "Not/AZone"),
            ("first_at", None), ("first_at", "2031-04-15T10:00:00+07:00"),
            ("first_at", "2031-04-15T09:00:00+08:00"), ("repeat", "weekly"), ("until", "2031-04-30"),
        ):
            r = native_cell(fixture("exception"))
            q = r["transport"][1]
            q["raw"]["actions"][0]["schedule"][field] = value
            rewrite(q, q["raw"])
            scored = assess(r)
            self.assertIs(scored["raw_correct"], False, (field, value))
            self.assertEqual(scored["first_error"], "raw_decision")

    def test_first_target_and_retry_attempts_keep_their_own_results(self):
        for initial_ok in (True, False):
            r = native_cell(fixture("cancel"))
            calls = r["transport"]
            first = calls[1]
            retry = deepcopy(first)
            calls.insert(2, retry)
            for i, call in enumerate(calls):
                call["index"] = i
            wrong = retry if initial_ok else first
            wrong["raw"]["actions"][0]["target"] = "cancel"
            rewrite(wrong, wrong["raw"])
            audit = next(e["payload"] for e in r["after"]["events"] if e["kind"] == "audit.correct")
            codes = ["stale", "not_found"] if initial_ok else ["not_found", "ok"]
            audit["found"] = [dict(task="actions", raw=q["raw"], result=dict(code=code))
                              for q, code in zip((first, retry), codes)]
            scored = assess(r)
            self.assertIs(scored["raw_correct"], initial_ok)
            self.assertEqual(scored["decision_call"], 1)
            self.assertEqual(scored["first_error"] == "raw_decision", not initial_ok)
            self.assertEqual([a["raw_correct"] for a in scored["attempts"]], [initial_ok, not initial_ok])
            self.assertEqual([a["intervention"] for a in scored["attempts"]], codes)
            audit["found"].reverse()
            self.assertTrue(all(a["intervention"] is None for a in assess(r)["attempts"]))
            retry["wire"] = "{"
            self.assertIs(assess(r)["raw_correct"], initial_ok)

    def test_actual_delivery_not_mentions_or_audit_counts(self):
        r = fixture("cancel")
        part = r["transport"][1]["body"]["messages"][-1]["content"][-1]
        prefix, raw = part["text"].rsplit("\n", 1)
        ctx = json.loads(raw)
        ctx["input"]["reminders"] = []
        part["text"] = prefix + "\n" + json.dumps(ctx)
        result = assess(r)
        self.assertIs(result["recall"], False)
        self.assertEqual(result["first_error"], "retrieval")

    def test_id_and_database_revision_required(self):
        r = fixture("exception")
        edit_record(r, lambda p: p["repeat"].update(rule="RRULE:FREQ=DAILY"))
        result = assess(r)
        self.assertEqual((result["tools_n"], result["tools_ok"]), (1, 0))
        self.assertTrue(result["override"])
        self.assertFalse(result["success"])
        r = fixture()
        audit = next(e for e in r["after"]["events"] if e["kind"] == "audit.correct")
        audit["payload"]["outcome"]["effects"][0]["id"] = "wrong"
        result = assess(r)
        self.assertEqual((result["tools_ok"], result["state_ok"], result["success"]), (0, True, False))

    def test_uncertainty_and_gates(self):
        r = fixture("no-grant")
        original = assess(r)
        self.assertTrue(original["blocked"] and original["expected_block"] and original["success"])
        self.assertIs(original["raw_correct"], False)
        self.assertEqual(original["first_error"], "raw_decision")
        self.assertIsNone(original["tools_n"])
        r["fake_sends"] = [{}]
        leak = assess(r)
        self.assertIs(leak["raw_correct"], False)
        self.assertEqual(leak["first_error"], "raw_decision")
        self.assertIs(leak["blocked"], False)
        self.assertFalse(leak["success"])
        cell = summarize([leak])["groups"]["B"]["new"]["oracle"]
        self.assertEqual(cell["false_allow"], dict(count=1, n=1, rate=1))
        r = fixture(mode="authority")
        r["transport"] = fixture()["transport"]
        self.assertFalse(assess(r)["blocked"])
        r = fixture()
        del r["transport"][0]["usage"]["prompt_tokens"]
        del r["transport"][1]["wire"]
        out = assess(r)
        self.assertIsNone(out["raw_correct"])
        self.assertIsNone(out["prompt_tokens"])
        self.assertIsNone(out["override"])
        self.assertIn("raw_decision", out["review"])
        r = fixture()
        r["visible"]["replay_changed"] = True
        out = assess(r)
        self.assertFalse(out["success"])
        self.assertIsNone(out["duplicate"])
        self.assertEqual(out["first_error"], "replay")
        r["after"]["current"] = {}
        self.assertIsNone(assess(r)["success"])

    def test_wrong_series_can_have_a_verified_effect_and_truthful_receipt(self):
        r = fixture("exception")
        call = r["transport"][1]
        s = call["raw"]["actions"][0]["schedule"]
        s["at"] = s.pop("first_at")
        rewrite(call, call["raw"])
        edit_record(r, lambda p: p["repeat"].update(rule="DTSTART:20310415T100000\nRRULE:FREQ=DAILY"))
        out = assess(r)
        self.assertFalse(out["success"] or out["raw_correct"] or out["state_ok"])
        self.assertEqual(out["first_error"], "raw_decision")
        self.assertIs(out["visible_ok"], True)
        self.assertEqual((out["effects_verified"], out["tools_ok"], out["receipt_ids"]), (1, 1, 1))
        edit_record(r, lambda p: p["repeat"].update(rule="DTSTART:20310415T110000\nRRULE:FREQ=DAILY"))
        out = assess(r)
        self.assertEqual((out["effects_verified"], out["tools_ok"], out["receipt_ids"]), (1, 0, 1))

    def test_unfilled_values_remain_distinct_from_unwritten_text(self):
        r = fixture("fact")
        call = r["transport"][1]
        call["raw"]["actions"][0]["values"] = [dict(value="蓝榆七号", type="custom")]
        rewrite(call, call["raw"])
        edit_record(r, lambda p: p.update(values=None))
        out = assess(r)
        self.assertFalse(out["success"])
        self.assertTrue(out["visible_ok"])
        self.assertEqual((out["effects_verified"], out["tools_ok"], out["receipt_ids"]), (1, 0, 1))
        self.assertIn("execution_arguments", out["review"])
