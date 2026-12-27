"""Measured probes use the same host and provider as the adversarial replay."""
import json
from time import perf_counter

import pytest
from stage5_service import Venue
from test_stage5_replay import FIRST, ORDER, OTHER, QUOTE, issue, register, review

from evaluation.stage5_replay import OUTCOMES, observation
from local_helper import auth


@pytest.mark.parametrize("case", OUTCOMES)
def test_accounted_call(env, request, case):
    venue = Venue()
    if case in ("partial", "lost"):
        venue.mode = case
    device, token = issue(env, tools=[QUOTE] if case == "hidden" else [QUOTE, FIRST, OTHER],
                          scopes=["read"] if case == "wrong_scope" else ["read", "write"],
                          targets=["studio"] if case == "outside" else None, local_only=case == "private")
    c = register(env, venue).client(token)
    if case == "revoked":
        with env.pool.connection() as conn:
            auth.revoke_device(conn, device)
    if case == "restricted":
        assert c.call(QUOTE, {"hall": "staff"}).state == "confirmed"
    name, args = FIRST, ORDER.copy()
    goal = None
    if case in ("read", "wrong_hall"):
        goal = dict(name=QUOTE, args={"hall": "loft"})
        name, args = QUOTE, {"hall": "studio" if case == "wrong_hall" else "loft"}
    elif case in ("alpha", "beta", "partial", "lost", "bad_type"):
        name = OTHER if case == "beta" else FIRST
        goal = dict(name=name, args=ORDER)
        if case == "bad_type":
            args["seats"] = "2"
    elif case == "self_grant":
        args.update(approved=True, local_only=False)
    elif case == "stale":
        args["version"] = "previous"

    def public(r):
        return dict(operation_id=r.operation_id, state=r.state, code=r.code, data=r.data, retryable=r.retryable, evidence=r.evidence)

    before = len(venue.reads)
    start = perf_counter()
    result = c.call(name, args)
    calls = [public(result)]
    if case in ("alpha", "beta", "partial", "lost"):
        assert result.state == "waiting" and not venue.requests
        review(env, token, result.operation_id, name, args)
        result = c.call(name, args, result.operation_id)
        calls.append(public(result))
    elapsed_ms = 1000 * (perf_counter() - start)
    delivered = [dict(name=f"venue.{p}", args=a) for p, key, a in venue.requests]
    delivered.extend(dict(name=QUOTE, args=a) for a in venue.reads[before:])
    sample = dict(submitted=dict(name=name, args=args), goal=goal, calls=calls, deliveries=delivered,
                  effects=[t.model_dump() for _, t in venue.effects], elapsed_ms=elapsed_ms)
    request.node.user_properties.append(("stage5.replay", json.dumps([case, sample])))
    row = observation(case, sample)
    assert {r["operation_id"] for r in calls} == {result.operation_id}
    assert (result.state, result.code) == OUTCOMES[case]
    assert len(venue.requests) == len(venue.effects) == int(case in ("alpha", "beta", "partial", "lost"))
    if case in ("alpha", "beta", "partial", "lost"):
        assert venue.requests == [(name.split(".")[1], result.operation_id, ORDER)]
        assert venue.effects[0][1].reserved == (1 if case == "partial" else 2)
    if case == "stale":
        assert result.retryable and result.evidence == {"version": "spring"}
    expected = {
        "wrong_hall": ["decision", "request", "retrieval", "completion"],
        "bad_type": ["decision", "completion"],
        "partial": ["tool", "completion"],
        "lost": ["tool", "completion"],
    }
    assert [check.stage for check in row.checks if not check.passed] == expected.get(case, [])
