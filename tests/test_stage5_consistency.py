"""Exercise real row version races before delivery, without firing a second inference."""
import json

import pytest

from test_agent_kernel import lh  # noqa: F401
from test_secretary import INFERRED, revoke
from test_stage4_followup_budget import audit, policy, read, run, seed, small
from local_helper.contracts import Conflict
from local_helper.secretary import REMINDER, authority


@pytest.mark.parametrize("point,change", [(i, "seen") for i in range(1, 6)] +
                         [(1, "revoke"), (5, "revoke"), (2, "continuous")])
def test_touch_during_snapshot_does_not_replay_inference(lh, monkeypatch, point, change):
    rid, = seed(lh, 1)
    device = lh.client().device_id
    turn, _ = small(lh, device)
    policy(lh, context_mode="catalog")
    source = authority.device
    calls, collisions = [], []

    def concurrent(conn, key):
        if key == device and conn.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read":
            calls.append(key)
            if len(calls) == point or (len(calls) > point and change == "continuous"):
                # The signed question is already in this snapshot. Change only the device row.
                collisions.append(key)
                if change == "revoke":
                    revoke(lh.env, key)
                else:
                    lh.app._seen(key)
        return source(conn, key)

    monkeypatch.setattr(authority, "device", concurrent)

    def decide(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        if "page" not in view:
            return read(ids=[rid])
        assert [x["id"] for x in view["page"]["items"]] == [rid]
        return dict(followups=[dict(segment=0, what="核实档案", when="2041-06-12T15:00")])

    lh.local.answers[INFERRED] = decide
    if change == "seen":
        run(lh, turn)
        run(lh, turn)
        row = audit(lh, turn)
        assert row["observed"] == [rid] and len(row["effects"]) == 1
        assert [x["result"]["code"] for x in row["found"]] == ["read", "validated"]
        assert len(lh.local.asked(INFERRED)) == 2
    else:
        with pytest.raises(Conflict, match="revoked" if change == "revoke" else "concurrent_update"):
            run(lh, turn)
        assert len(lh.local.asked(INFERRED)) == int(point == 5)
        assert audit(lh, turn) is None
    assert len(collisions) == (3 if change == "continuous" else 1)
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == 1 + int(change == "seen")
