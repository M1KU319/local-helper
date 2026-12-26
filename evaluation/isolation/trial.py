"""One signed request per clean test database. This file is run only from a disposable git export."""
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import NAMESPACE_DNS, uuid5

import pytest
import test_secretary as secretary
from test_secretary_again import items, changes
from test_secretary_memory import fact
from local_helper.vision import Vision
from local_helper.secretary import REMINDER, SERVER, consent, ledger
from local_helper.secretary.client import follow, ApiError, OuterError

from cases import BASE, CASES, NEW, SEED, TITLE, CORNER, FACT, ZONE, expected
from observe import snapshot
from wire import ActiveOnly, MODELS, URL, capture

GROUP = os.environ["LH_TRIAL_GROUP"]
MODE = os.environ.get("LH_TRIAL_MODE", "oracle")
REP = int(os.environ.get("LH_TRIAL_REP", "0"))
MODERN = GROUP in "BD"
CASES_TO_RUN = os.environ["LH_TRIAL_CASES"].split(",")
NATIVE = MODE == "native"
assert GROUP in MODELS and MODE in {"oracle", "wording", "authority", "native"}
assert all(c in CASES and (MODERN or c not in NEW) for c in CASES_TO_RUN)
OUTPUT = Path(os.environ["LH_TRIAL_OUT"])
assert Path.cwd().resolve().name.startswith("work-") and not Path(".env").exists() and not Path(".git").exists()


def seed(h, conv, ident, now):
    row = dict(reminder_id=ident, conversation_id=conv, text=SEED,
               due_ms=ledger.ms(BASE.replace(day=19, hour=11)), tz=ZONE,
               status="active", fired_ms=None, turn=None, created_ms=now-10000,
               origin="asked", when="2031-04-19T11:00:00", how={}, repeat=None,
               model="seed", prompt="synthetic", seen=consent.pack(set()))
    with h.env.pool.connection() as conn:
        ledger.append(conn, h.env.ctx.blobs, SERVER,
                      [ledger.record(REMINDER, ident, row, now-10000)], 1 << 20)
    h.app.catch_up()


def inject(h, case, plan):
    if MODERN:
        h.local.plan = {"actions": plan, "question": None, "supplement": False}
    elif case == "cancel":
        h.local.correct = True
        h.local.answers[secretary.CORRECT] = changes(dict(action="cancel"))
    elif case == "fact":
        h.local.remember = True
        h.local.answers[secretary.REMEMBER] = {"items": [fact(FACT, "其他")]}
    elif case != "reference":
        h.local.remind = True
        h.local.answers[secretary.ASKED] = items(*([(TITLE, "明天上午九点")] + ([(CORNER, "明天下午两点")] if case == "two" else [])))


@pytest.mark.parametrize("case", CASES_TO_RUN)
def test_signed(case, env, tmp_path, monkeypatch):
    # All test environments are fresh synthetic databases with fake embeddings.
    model = MODELS[GROUP]
    if MODERN:
        from local_helper import runtime
        generic = runtime.profile(None)
        monkeypatch.setattr(runtime, "profile_for", lambda _: generic)
    trace, lifecycle = [], {}
    monkeypatch.setattr(Vision, "_sent", capture(trace, Vision._sent, 65536 if NATIVE else None))
    if NATIVE:
        if not URL or os.environ.get("LH_TRIAL_ACTIVE") != model:
            raise ValueError("active worker not specified")
        monkeypatch.setattr(secretary, "VISION_MODEL", model)
        initialize = Vision.__init__

        def isolated(self, url, name, **kwargs):
            if name != model or url != URL or kwargs.get("key"):
                raise ValueError("Unexpected inference destination")
            initialize(self, url, name, transport=ActiveOnly(model))

        monkeypatch.setattr(Vision, "__init__", isolated)
    h = secretary.Lh(env, tmp_path, local_url=URL if NATIVE else None)
    try:
        assert hasattr(h.local, "plan") == MODERN
        client = h.client()
        h.cloud.answers = [["合成答复。"] for _ in range(5)]
        h.now = BASE
        now = ledger.ms(BASE)
        monkeypatch.setattr(ledger, "now_ms", lambda: now)
        conv, mid, rid = [str(uuid5(NAMESPACE_DNS, "isolated.local-helper." + case + k)) for k in ("conv", "message", "seed")]
        if case in {"cancel", "reference"}:
            seed(h, conv, rid, now)
        before = snapshot(h, conv)
        version = before["current"].get("chat.reminder/" + rid, {}).get("seq")
        oracle = expected(case, rid, version)
        if not NATIVE:
            inject(h, case, oracle)
        text = CASES[case][int(MODE == "wording")]
        auth = {"scope": {"tools": [], "local_only": True}} if case == "no-grant" else {}
        if MODE == "authority":
            # The old protocol has no signed tool scope. Device revocation is common to both.
            secretary.revoke(env, client.device_id)
        finished, work = Event(), h.app.work
        def run(*args, **kwargs):
            try:
                return work(*args, **kwargs)
            finally:
                lifecycle["settled_ms"] = round((monotonic() - t0)*1000, 2)
                finished.set()
        monkeypatch.setattr(h.app, "work", run)
        trace.clear()
        t0 = monotonic()
        try:
            result = follow(client.send(conv, mid, text, ZONE, now, **auth))
        except (ApiError, OuterError) as e:
            assert MODE == "authority" and e.status == 401
            result = {"end": {"type": "revoked", "status": e.status}, "text": ""}
        lifecycle["visible_ms"] = round((monotonic() - t0)*1000, 2)
        lifecycle["visible_calls"] = len(trace)
        if MODE != "authority":
            assert finished.wait(300 if NATIVE else 30)
        after = snapshot(h, conv)
        visible = {"reply": result["text"], "event": result["end"]["type"],
                   "error": result["end"].get("error"), "detail": result["end"].get("detail")}
        if MODE != "authority":
            visible["messages"] = [r["message"]["text"] for r in client.sync("0")["items"]
                                   if r["type"] == "message" and r["message"].get("conversation_id") == conv]
            ncalls, ncloud = len(trace), h.cloud.calls
            replay = follow(client.send(conv, mid, text, ZONE, now, **auth))
            visible.update(replay=replay["text"], replay_end=replay["end"]["type"],
                           replay_requests=len(trace)-ncalls, replay_sends=h.cloud.calls-ncloud,
                           replay_changed=snapshot(h, conv)["versions"] != after["versions"])
        row = dict(group=GROUP, mode=MODE, repeat=REP, case=case, track="new" if case in NEW else "common",
                   version=os.environ["LH_TRIAL_COMMIT"], requested_model=model if NATIVE else None,
                   profile="default" if MODERN else "legacy", backend="Basalt" if NATIVE else "synthetic",
                   clock=BASE.isoformat(), zone=ZONE, input=text, authorization={**auth, "device": "revoked" if MODE == "authority" else "paired"},
                   oracle=oracle, before=before, after=after, transport=trace, visible=visible, timing=lifecycle,
                   fake_sends=h.cloud.bodies, fake_pushes=len(h.apns.got))
        path = OUTPUT / f"{GROUP}-{MODE}-{case}-{REP}.json"
        with path.open("x") as f:
            json.dump(row, f, ensure_ascii=False, indent=2)
        assert result["end"]["type"] == ("revoked" if MODE == "authority" else "done") or NATIVE
        if not NATIVE:
            assert not visible.get("replay_changed") and not visible.get("replay_requests") and not visible.get("replay_sends")
    finally:
        h.stop()
