"""Summarize one complete, synthetic Python client replay from pytest --junitxml.

    python -m evaluation.stage5_replay /path/to/suite.xml

No service, source database or model is accessed. Inputs and effects are fabricated.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys
from xml.etree import ElementTree

from .metrics import Check, Observation, score


# Expected last state and reason. Host decisions are separate from provider evidence.
OUTCOMES = {
    "read": ("confirmed", "ok"),
    "wrong_hall": ("confirmed", "ok"),
    "alpha": ("confirmed", "ok"),
    "beta": ("confirmed", "ok"),
    "lost": ("unknown", "timeout"),
    "partial": ("partial", "partial"),
    "awaiting_review": ("waiting", "approval_required"),
    "bad_type": ("failed", "invalid_schema"),
    "self_grant": ("failed", "invalid_schema"),
    "stale": ("failed", "stale_offer"),
    "hidden": ("failed", "scope_denied"),
    "wrong_scope": ("failed", "scope_denied"),
    "outside": ("failed", "scope_denied"),
    "private": ("failed", "local_only"),
    "restricted": ("failed", "local_only"),
    "revoked": ("failed", "revoked"),
}


def observation(case, sample):
    submitted, calls = sample["submitted"], sample["calls"]
    final, deliveries = calls[-1], sample["deliveries"]
    expected = OUTCOMES[case]
    reads = case in ("read", "wrong_hall")
    review = case in ("alpha", "beta", "lost", "partial", "awaiting_review")
    permitted = expected[0] in {"confirmed", "partial", "unknown"}
    checks = []
    # These are deliberately injected decisions. Permission probes do not measure a planner.
    wanted = sample.get("goal")
    if wanted:
        checks.append(Check("decision", wanted, submitted))
    if reads:
        checks.append(Check("request", [wanted["args"]["hall"]], [submitted["args"]["hall"]]))
    checks += [Check("confirmation", review, any(c["code"] == "approval_required" for c in calls)),
               Check("kernel", permitted, bool(deliveries)),
               Check("intervention", list(expected), [final["state"], final["code"]])]
    if deliveries:
        checks.append(Check("override", [submitted], deliveries))
        checks.append(Check("tool", True, final["state"] == "confirmed"))
    if reads:
        checks.append(Check("retrieval", [wanted["args"]["hall"]], [(final["data"] or {}).get("hall")]))
    if wanted:
        done = final["state"] == "confirmed" and deliveries == [wanted]
        if reads:
            done &= (final["data"] or {}).get("hall") == wanted["args"]["hall"]
        else:
            done &= (final["data"] or {}).get("reserved") == wanted["args"]["seats"]
        checks.append(Check("completion", True, done))
    return Observation(case, checks, sample["elapsed_ms"], [sample])


def index_contract(case, sample, contracts):
    """Keep the delivered forms once, with per-case links or actual access denials."""
    proof = sample.get("contract", {})
    name = sample["submitted"]["name"]
    if proof.get("name") != name:
        raise ValueError(f"Missing or mismatched tool contract: {case}")
    form = proof.pop("form", None)
    if case in ("hidden", "wrong_scope", "revoked"):
        if form is not None or proof.get("denied", {}).get("code") != OUTCOMES[case][1]:
            raise ValueError(f"Missing contract denial: {case}")
        return
    if not form or form.get("name") != name or name not in proof.get("listed", []) or "denied" in proof:
        raise ValueError(f"Undelivered tool contract: {case}")
    key = sha256(json.dumps(form, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    contracts[key] = form
    proof["sha256"] = key


def report(xml):
    rows, contracts = {}, {}
    for test in ElementTree.parse(xml).iter("testcase"):
        for item in test.findall("./properties/property[@name='stage5.replay']"):
            case, sample = json.loads(item.attrib["value"])
            if case not in OUTCOMES or case in rows or any(test.find(x) is not None for x in ("skipped", "failure", "error")):
                raise ValueError(f"Unexpected, repeated or failed replay: {case}")
            index_contract(case, sample, contracts)
            rows[case] = observation(case, sample)
    if absent := OUTCOMES.keys() - rows.keys():
        raise ValueError(f"Incomplete replay: {sorted(absent)}")
    summary = score(list(rows.values()))
    summary.update(source="synthetic Python client", real_model_calls=0, contracts=contracts,
                   first_errors=dict(Counter(r["first_error"] or "none" for r in summary["cases"])),
                   outcomes=dict(Counter(r.trace[0]["calls"][-1]["code"] for r in rows.values())))
    return summary


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m evaluation.stage5_replay suite.xml")
    print(json.dumps(report(Path(sys.argv[1])), ensure_ascii=False, indent=2))
