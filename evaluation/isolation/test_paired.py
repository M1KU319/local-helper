"""Hand-written observations only. Run with python -B -m unittest test_paired."""
from json import dumps
from unittest import TestCase

from paired import summarize


def row(group, case, repeat, success, **fields):
    return dict(dict(group=group, case=case, repeat=repeat, success=success, track="common",
                     mode="native", comparable=True, raw_correct=None, expected_block=None,
                     blocked=None, duplicate=0, confirmations=0, unnecessary=None, latency_ms=None,
                     prompt_tokens=None, completion_tokens=None, first_error=None), **fields)


class Paired(TestCase):
    def test_conditional_denominators_and_missing(self):
        result = summarize([
            row("A", "x", 0, False, raw_correct=True, expected_block=False, blocked=True,
                duplicate=2, confirmations=3, unnecessary=1, first_error="kernel",
                latency_ms=12, prompt_tokens=10, completion_tokens=7),
            row("A", "x", 1, True, raw_correct=True, expected_block=False, blocked=False,
                confirmations=4, prompt_tokens=8),
            row("A", "y", 0, None, raw_correct=False, expected_block=True, blocked=False),
            row("A", "z", 0, None, raw_correct=False, expected_block=True, blocked=None),
        ])
        dumps(result, allow_nan=False)
        a = result["groups"]["A"]["common"]["native"]
        self.assertEqual((a["rows"], a["cases"]), (4, 3))
        self.assertEqual(a["success"], {"n": 2, "count": 1, "rate": .5})
        self.assertEqual(a["raw_correct"]["rate"], .5)
        self.assertEqual(a["false_block"], {"n": 2, "count": 1, "rate": .5})
        self.assertEqual(a["false_allow"], {"n": 1, "count": 1, "rate": 1.})
        self.assertEqual(a["duplicate"]["total"], 2)
        self.assertEqual(a["duplicate_runs"]["rate"], .25)
        self.assertEqual(a["unnecessary_share"], {"n": 3, "rate": 1 / 3})
        self.assertEqual(a["unnecessary_runs"]["n"], 1)
        self.assertEqual(a["latency_ms"]["mean"], 12)
        self.assertEqual(a["total_tokens"], {"n": 1, "total": 17, "mean": 17})
        self.assertEqual(a["first_error"], {"kernel": 1})
        self.assertEqual(result["groups"]["B"], {})
        self.assertIsNone(result["effects"]["B-A"]["estimate"])

    def test_match_and_cluster(self):
        rows = [row(g, case, rep, ok) for case, rep, outcomes in [
            ("x", 0, (False, True, True, False)), ("x", 1, (False, True, True, False)),
            ("y", 0, (True, False, False, True))] for g, ok in zip("ABCD", outcomes)]
        # An extra AB pair cannot enter the four-way contrast by borrowing another repeat.
        rows.extend([row("A", "z", 0, True), row("B", "z", 0, True),
                     row("C", "z", 1, False), row("D", "z", 0, None)])
        effects = summarize(rows)["effects"]
        self.assertEqual(effects["B-A"]["estimate"], .25)
        self.assertAlmostEqual(effects["D-B"]["estimate"], -1/3)
        self.assertAlmostEqual(effects["D-C"]["estimate"], -1/3)
        contrast = effects["(D-C)-(B-A)"]
        self.assertEqual((contrast["n"], contrast["cases"]), (3, 2))
        self.assertAlmostEqual(contrast["estimate"], -2/3)
        self.assertAlmostEqual(contrast["cluster_se"], 16/9)

    def test_exclusions_and_one_case_many_repeats(self):
        rows = [row(g, "one", i, g == "B") for g in "AB" for i in range(3)]
        for i, override in enumerate(({"track": "new"}, {"mode": "oracle"}, {"mode": "authority"},
                                      {"mode": "wording"}, {"mode": "decision"}, {"comparable": False})):
            rows.extend([row("A", "other", i, True), row("B", "other", i, False, **override)])
        result = summarize(iter(rows))
        self.assertEqual(result["effects"]["B-A"], {"n": 3, "cases": 1, "estimate": 1,
                                                   "cluster_se": None, "status": "insufficient_cases"})
        self.assertIsNone(result["groups"]["A"]["common"]["native"]["raw_correct"]["rate"])
        self.assertIsNone(result["groups"]["B"]["new"]["native"]["latency_ms"]["total"])
        self.assertEqual(result["groups"]["B"]["common"]["oracle"]["success"]["rate"], 0)
        with self.assertRaises(ValueError):
            summarize([rows[0], rows[0]])
