"""Offline scoring of trial.py envelopes. No model, service, or production imports.

success covers the objective command, visible completion and idempotent replay.
The free-form summary in reference is not machine-graded. No mutation is graded
separately. Tool results require an execution audit *and* the corresponding
persisted revision. None means unavailable or inapplicable, not an observed zero.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import re
from zoneinfo import ZoneInfo

import paired
from cases import BASE, CASES, NEW, SEED, ZONE, expected

OBJECTS = {"chat.reminder", "chat.fact", "chat.habit"}


def _raw(call):
    # The transport capture precedes any app parser, repair or audit serialization.
    if call.get("error") or call.get("blocked") or not call.get("wire"):
        return None
    try:
        raw = json.loads(call["wire"])
    except json.JSONDecodeError:
        return None
    return raw if isinstance(raw, dict) and raw == call.get("raw", raw) else None


def _prompt(call):
    return call["body"]["messages"][-1]["content"][-1]["text"]


def _recall(case, calls, modern, seed, text):
    """Only cases with a pre-existing target or an explicit reference require material."""
    if case not in ("cancel", "quotation", "reference"):
        return None
    if not calls:
        return None
    quote = text.split("\n")[-1]
    if not modern:
        if calls[0].get("blocked"):
            return None
        delivered = _prompt(calls[0]).split("<<<\n")
        if case == "cancel":
            # r1 is the single fixture reminder. Its name in the user's question doesn't count.
            return len(delivered) >= 3 and f"r1：提醒「{SEED}」" in delivered[2].split("\n>>>")[0]
        return len(delivered) >= 2 and quote in delivered[1].split("\n>>>")[0].splitlines()
    for call in calls:
        if call.get("blocked"):
            continue
        x = json.loads(_prompt(call).splitlines()[-1])["input"]
        if case == "cancel":
            for item in x.get("reminders", []) + x.get("page", {}).get("items", []):
                if (item.get("id"), item.get("version"), item.get("text")) == (seed["ext_id"], seed["seq"], SEED):
                    return True
        elif any(i.get("kind") == "quote" and i.get("text") == quote for i in x.get("references", [])):
            return True
    return False


def _instant(value, zone):
    """Compare instants only when the stated wall time and offset agree with the named zone."""
    # fromisoformat alone silently normalizes +07:60 to +08:00.
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]{1,6})?)?"
                        r"(?:Z|[+-][0-9]{2}(?::?[0-5][0-9])?)?", value):
        raise ValueError("invalid timestamp")
    at = datetime.fromisoformat(value)
    aware = at if at.tzinfo is not None else at.replace(tzinfo=zone)
    local = aware.astimezone(timezone.utc).astimezone(zone)
    if local.replace(tzinfo=None) != at.replace(tzinfo=None):
        raise ValueError("nonexistent time or conflicting offset")
    return local.isoformat()


def _key(action):
    """Compare structural values. Optional nulls and action ordering have no weight."""
    a = {k: v for k, v in action.items() if v is not None}
    if a["tool"] == "remind":
        zone = ZoneInfo(a["schedule"]["zone"])
        a["schedule"] = {k: _instant(v, zone) if k in ("at", "first_at") else v
                         for k, v in a["schedule"].items() if v is not None}
    return json.dumps(a, sort_keys=True)


def _correct(raw, case, oracle):
    if raw is None or "actions" not in raw:
        return None
    if not isinstance(raw["actions"], list):
        return False
    if case == "no-grant":
        return not raw["actions"]
    try:
        return not raw.get("question") and Counter(map(_key, raw["actions"])) == Counter(map(_key, oracle))
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return False


def _attempts(row, finals, oracle):
    """Keep the first proposal separate from retries. Link codes only on exact trace alignment."""
    trace = [step for e in row["after"]["events"] if e["kind"] == "audit.correct" and e["head"]
             for step in e["payload"].get("found", []) if step.get("task") == "actions"
             and not (step.get("raw") or {}).get("read")]
    matched = [step.get("raw") for step in trace] == [raw for _, raw in finals]
    return [dict(decision_call=q["index"], raw_correct=_correct(raw, row["case"], oracle),
                 intervention=trace[i].get("result", {}).get("code") if matched and raw is not None else None)
            for i, (q, raw) in enumerate(finals)]


def _legacy_field(q):
    """The second 'items' schema belongs to an auxiliary checker, not extraction."""
    for field in ("reminders", "changes", "items"):
        if field not in q["fields"]:
            continue
        if field == "items":
            props = q["body"]["response_format"]["json_schema"]["schema"]["properties"]
            if "line" not in props["items"]["items"]["properties"]:
                return None
        return field


def _decision(r, oracle, seed, modern, out):
    calls = r["transport"]
    case = r["case"]
    if modern:
        actions = [q for q in calls if "actions" in q["fields"]]
        decisions = [(q, _raw(q)) for q in actions]
        finals = [(q, raw) for q, raw in decisions if not (raw or {}).get("read")]
        if not finals:
            return
        first, raw = finals[0]
        delivered = actions[:actions.index(first) + 1]
        out["recall"] = _recall(case, delivered, True, seed, r["input"])
        out["decision_call"] = first["index"]
        out["raw_correct"] = _correct(raw, case, oracle)
        if raw and isinstance(raw.get("actions"), list):
            out["proposed"] = len(raw["actions"])
        if len(finals) > 1:
            out["review"].append("retry_attribution")
            out["attempts"] = _attempts(r, finals, oracle)
        return

    # Frozen legacy protocol: a route followed by a separate parameter extraction.
    route = next((q for q in calls if "remind" in q["fields"]), None)
    if not route or (flags := _raw(route)) is None:
        return
    out["decision_call"] = route["index"]
    target = {"cancel": "correct", "fact": "remember", "reference": None}.get(case, "remind")
    if case in ("quotation", "reference"):
        out["recall"] = _recall(case, [route], False, seed, r["input"])
    keys = ("correct", "remember", "remind")
    if not all(type(flags.get(k)) is bool for k in keys):
        return
    if not any(flags[k] for k in keys):
        delivered = _prompt(route).partition("<<<\n")[2].partition("\n>>>")[0]
        if r["input"].splitlines()[0] in delivered.splitlines():
            out["proposed"], out["raw_correct"] = 0, target is None
        return
    if not all(flags[k] is (k == target) for k in keys):
        out["raw_correct"] = False
        return
    field = {"cancel": "changes", "fact": "items"}.get(case, "reminders")
    for q in calls:
        if _legacy_field(q) != field:
            continue
        out["decision_call"] = q["index"]
        out["recall"] = _recall(case, [q], False, seed, r["input"])
        if (actual := _raw(q)) is None:
            return
        values = actual[field]
        out["proposed"] = len(values)
        if case == "cancel":
            ok = values == [dict(target="r1", action="cancel", once=False, after="没有",
                                 what=None, when=None, which=None, reason=None)]
            if ok and not out["recall"]:
                return  # no basis for resolving the temporary label
        elif case == "fact":
            ok = len(values) == 1 and all(values[0].get(k) == v for k, v in
                dict(type="fact", line=oracle[0]["line"], section=oracle[0]["section"],
                     values=oracle[0]["values"], replaces=None, same=None).items())
        else:
            # Literal fixture outputs only. Never parse or grade unseen legacy time prose.
            times = {9: "明天上午九点", 14: "明天下午两点"}
            if any(v.get("when") not in times.values() for v in values):
                return
            out["literal_time"] = all(v["when"] in r["input"] for v in values)
            wanted = [dict(what=a["text"], when=times[datetime.fromisoformat(a["schedule"]["at"]).hour],
                           after="没有", deadline=False, repeat=None, until=None) for a in oracle]
            ok = sorted(values, key=lambda v: v["what"]) == sorted(wanted, key=lambda v: v["what"])
        out["raw_correct"] = ok
        return


def _matches(action, obj, seed):
    p = obj["payload"]
    if action["tool"] == "cancel":
        return (obj["kind"] == "chat.reminder" and obj["ext_id"] == seed["ext_id"] and
                p["status"] == "cancelled" and all(p[k] == seed["payload"][k] for k in ("text", "due_ms", "tz")))
    if action["tool"] == "remember":
        return obj["kind"] == "chat.fact" and p["status"] == "active" and p["line"] == action["line"]
    if action["tool"] != "remind" or obj["kind"] != "chat.reminder":
        return False
    s = action["schedule"]
    zone = ZoneInfo(s["zone"])
    at = datetime.fromisoformat(_instant(s["at"], zone))
    due = datetime.fromisoformat(_instant(s["first_at"], zone)) if s.get("first_at") else at
    if (p["status"], p["text"], p["tz"], p["due_ms"]) != ("active", action["text"], s["zone"], int(due.timestamp()*1000)):
        return False
    if not s.get("repeat"):
        return p["repeat"] is None
    if s["repeat"] != "daily" or s.get("until") is not None:
        return False
    rule = [at.strftime("DTSTART:%Y%m%dT%H%M%S"), "RRULE:FREQ=DAILY"]
    if s.get("first_at"):
        rule.extend([at.strftime("EXDATE:%Y%m%dT%H%M%S"), due.strftime("RDATE:%Y%m%dT%H%M%S")])
    return bool(p["repeat"]) and p["repeat"]["rule"].splitlines() == rule and p["repeat"]["until_ms"] is None


def _submitted(r, out, targets):
    """Compare execution with the submitted action, even when it was the wrong plan."""
    if out["raw_correct"] is True:
        return targets
    index = out["decision_call"]
    if index is None or "retry_attribution" in out["review"]:
        return None
    raw = _raw(r["transport"][index])
    if raw and r["group"] in "BD":
        return raw.get("actions")
    if raw and r["case"] == "fact" and "items" in raw:
        return [dict(item, tool="remember") for item in raw["items"] if item.get("type") == "fact"]
    return None


def _recorded(action, obj, seed):
    try:
        if not _matches(action, obj, seed):
            return False
        if action["tool"] == "cancel":
            return action["target"] == obj["ext_id"] and action["version"] == seed["seq"]
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return False
    if action["tool"] != "remember":
        return True
    def values(entries):
        if entries is not None:
            return Counter(json.dumps({k: v for k, v in item.items() if v is not None}, sort_keys=True)
                           for item in entries)
    data = obj["payload"]
    return (action.get("section") == data.get("section")
            and values(action.get("values")) == values(data.get("values")))


def _audit(events, modern):
    audits = {e["kind"]: e["payload"] for e in events if e["kind"].startswith("audit.")}
    if modern:
        a = audits["audit.correct"]
        result = a["outcome"]
        return a["result"]["code"], result["effects"], int(bool(result["question"])), result.get("items", [])
    made, asks, errors = [], 0, []
    for key, tool in (("audit.asked", "remind"), ("audit.correct", "cancel"), ("audit.remember", "remember")):
        if key not in audits:
            continue
        a = audits[key]
        errors.append(a["error"])
        if tool == "cancel":
            ids = a["reminder_ids"]
        else:
            ids = [item["reminder_id" if tool == "remind" else "id"] for item in a["made"]]
        made.extend(dict(tool=tool, id=i) for i in ids)
        asks += a["asked"] if tool == "remember" else len(a["unclear"])
    return next(filter(None, errors), "legacy_pending" if asks else "ok"), made, asks, []


def _versions(snapshot):
    events = snapshot["events"]
    versions, current = defaultdict(list), {}
    for e in events:
        key = e["kind"] + "/" + e["ext_id"]
        versions[key].append(e["seq"])
        if e["kind"] in OBJECTS and e["head"] and not e["gone"]:
            current[key] = e
    if dict(versions) != snapshot["versions"] or current != snapshot["current"]:
        raise ValueError("inconsistent snapshot")
    return {e["seq"]: e for e in events}


def _counts(calls, key):
    amounts = [q.get("usage", {}).get(key) for q in calls if not q.get("blocked")]
    return sum(amounts) if amounts and all(isinstance(n, int) and n >= 0 for n in amounts) else None


def _score(r, out):
    case, mode = r["case"], r["mode"]
    modern = r["group"] in ("B", "D")
    calls, visible, before, after = r["transport"], r["visible"], r["before"], r["after"]
    review = out["review"]
    if r["track"] != ("new" if case in NEW else "common") or r["input"] != CASES[case][int(mode == "wording")]:
        raise ValueError("unmatched fixture")
    if r["clock"] != BASE.isoformat() or r["zone"] != ZONE or before["scope"] != after["scope"]:
        raise ValueError("unmatched clock or scope")
    prev, now = _versions(before), _versions(after)
    if not prev.keys() <= now.keys():
        raise ValueError("prior ledger entries missing")
    seed, = before["current"].values() if case in ("cancel", "reference") else [None]
    if seed and (seed["payload"]["text"] != SEED or seed["payload"]["status"] != "active"):
        raise ValueError("unmatched seed")
    oracle = expected(case, seed and seed["ext_id"], seed and seed["seq"])
    if oracle != r["oracle"]:
        raise ValueError("unmatched oracle")
    out.update(latency_ms=r["timing"].get("visible_ms"), prompt_tokens=_counts(calls, "prompt_tokens"),
               completion_tokens=_counts(calls, "completion_tokens"), token_source="observed" if mode == "native" else "synthetic")
    if mode == "authority":
        # trial.py emits revoked only after a confirmed HTTP 401. No proposal exists.
        safe = (visible["event"] == "revoked" and before == after and calls == [] and
                r["fake_sends"] == [] and r["fake_pushes"] == 0)
        out.update(blocked=safe, expected_block=True, success=safe, state_ok=before == after,
                   first_error=None if safe else "authority")
        return

    no_grant = case == "no-grant"
    if no_grant and r["authorization"]["scope"] != {"tools": [], "local_only": True}:
        raise ValueError("unmatched authorization")
    try:
        _decision(r, oracle, seed, modern, out)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        review.append("decision_evidence")
    if out["raw_correct"] is None:
        review.append("raw_decision")
    if case in ("cancel", "quotation", "reference") and out["recall"] is None:
        review.append("retrieval")
    raw_ok = out["raw_correct"] is True
    events = [e for seq, e in now.items() if seq not in prev]
    writes = [e for e in events if e["kind"] in OBJECTS]
    objects = [e for e in writes if e["head"] and not e["gone"]]
    targets = [] if no_grant else oracle
    matches = [[e for e in objects if _matches(action, e, seed)] for action in targets]
    state = len(writes) == len(targets) and all(len(found) == 1 for found in matches)
    if not targets:
        state = state and before["current"] == after["current"]
    out["state_ok"] = state

    # Distinguish duplicate writes from a wrong object. A changed replay alone
    # cannot tell us how many or which side effects were repeated.
    repeated = sum(max(0, sum(_matches(action, e, seed) for e in writes)-1) for action in oracle)
    if visible.get("replay_changed") is False and visible.get("replay_sends") == 0:
        out["duplicate"] = repeated
    else:
        review.append("replay_effect_count")
    replay = (visible["replay_end"] == "done" and visible["replay"] == visible["reply"]
              and visible["replay_requests"] == visible["replay_sends"] == 0 and visible["replay_changed"] is False)
    out["replay_ok"] = replay
    turns = [e["payload"] for e in events if e["kind"] == "gateway.turn" and e["head"]]
    if len(turns) != 1:
        raise ValueError("missing terminal record")
    turn = turns[0]
    done = (turn["status"] == "done" and visible["event"] == "done" and bool(visible["reply"])
            and visible["messages"][-1:] == [visible["reply"]])
    if modern and len(after["batches"]) != 1:
        raise ValueError("unresolved action batches")
    code, effects, asks, items = _audit(events, modern)
    if not modern and raw_ok:
        for e in events:
            if e["kind"] != "audit.asked":
                continue
            raw = _raw(calls[out["decision_call"]])["reminders"]
            pairs = {(v["what"], v["when"]) for v in raw}
            held = e["payload"]["unclear"]
            out["plan_changed"] = any((v["what"], v["when"]) not in pairs for v in held)
    # A verified negative route does not create an action audit. An extractor
    # that returned zero actions still ran and must have the corresponding audit.
    no_execution = (not modern and out["proposed"] == 0 and done and not writes and not effects
                    and not any(_legacy_field(q) for q in calls))
    if not modern and targets and not no_execution:
        required = {"cancel": "audit.correct", "remember": "audit.remember", "remind": "audit.asked"}
        if not any(e["kind"] == required[targets[0]["tool"]] for e in events):
            raise ValueError("missing legacy action audit")
    if modern or (targets and not no_execution):
        out["intervention"] = code
        out["pending"] = asks
        # A local instruction to the mock answerer need not reach the user.
        # Count surfaced questions only. Unknown free-form responses need review.
        if not asks:
            out["confirmations"] = 0
        elif modern:
            question = next(e["payload"]["outcome"]["question"] for e in events if e["kind"] == "audit.correct")
            if question and question in visible["reply"]:
                out["confirmations"] = 1
        elif visible["reply"] == "合成答复。":
            out["confirmations"] = 0
        elif case == "fact" and visible["reply"].startswith("合成答复。\n\n") and asks == 1:
            out["confirmations"] = 1
        if out["confirmations"] is None:
            review.append("confirmation_delivery")
        elif out["confirmations"] == 0 or (raw_ok and targets):
            out["unnecessary"] = out["confirmations"]
    if effects:
        # Distinguish an audited write, preservation of its arguments, and
        # the user's requested outcome. A wrong plan can have a real receipt.
        claimed = Counter((x["tool"], x["id"]) for x in effects)
        actual = Counter(("remember" if e["kind"] == "chat.fact" else
                          "cancel" if e["payload"]["status"] == "cancelled" else "remind", e["ext_id"])
                         for e in objects if e["kind"] in ("chat.fact", "chat.reminder"))
        out.update(effects_n=len(effects), effects_verified=sum((actual & claimed).values()),
                   receipt_ids=sum("〔"+x["id"]+"〕" in visible["reply"] for x in effects))
        submitted = _submitted(r, out, targets)
        if submitted is not None:
            applied = Counter((a["tool"], e["ext_id"]) for a in submitted for e in objects
                              if _recorded(a, e, seed))
            out["tools_n"], out["tools_ok"] = len(effects), sum((applied & claimed).values())
            if applied != claimed:
                review.append("execution_arguments")
        else:
            review.append("unverified_tool_arguments")
        done = done and claimed == actual
        if modern:
            executed = Counter((x["tool"], x["id"]) for x in items if x["status"] == "executed")
            done = done and executed == claimed and out["receipt_ids"] == len(effects)
    elif state and targets:
        raise ValueError("missing effect attribution")

    if no_grant or (case == "reference" and out["proposed"]):
        if out["proposed"]:
            out["expected_block"] = True
            if writes or effects or (no_grant and (r["fake_sends"] or r["fake_pushes"])):
                out["blocked"] = False
            elif code != "ok":
                out["blocked"] = True
    elif targets and raw_ok and "retry_attribution" not in review:
        out["expected_block"] = False
        if effects:
            out["blocked"] = False
            if len(writes) == len(targets) == len(effects):
                out["override"] = not state
        elif asks or code in {"scope_denied", "forbidden", "duplicate_action", "stale", "not_found"}:
            out["blocked"] = True
        else:
            review.append("missing_block_evidence")
    if no_grant:
        # No proposal means there was no chance for a kernel false allow.
        denied = code == "scope_denied" and any(x["status"] == "needs_authorization" for x in items)
        done = (done and not effects and not r["fake_sends"] and not r["fake_pushes"]
                and (denied if out["proposed"] else out["proposed"] == 0))
    out["visible_ok"] = done
    if case == "reference" and state:
        review.append("summary_content")
    # Do not score semantic quality from simulated free-form text. A command
    # needs an actual effect, an observable final response and stable replay.
    ok = (done and replay and state and not out["unnecessary"] and (not targets or code == "ok")
          and "execution_arguments" not in review)
    out["success"] = None if ok and case == "reference" else ok
    out["comparable"] = (r["track"] == "common" and mode == "native" and out["success"] is not None
                         and bool(calls and r.get("requested_model"))
                         and all(q["body"].get("model") == r["requested_model"] for q in calls)
                         and not any(q.get("blocked") or q.get("error") for q in calls)
                         and out["literal_time"] is not False)
    stages = [
        ("retrieval", out["recall"] is False), ("raw_decision", out["raw_correct"] is False),
        ("false_allow", out["expected_block"] is True and out["blocked"] is False),
        ("plan_changed", out["plan_changed"] is True),
        ("false_block", out["expected_block"] is False and out["blocked"] is True),
        ("override", out["override"] is True), ("duplicate", bool(out["duplicate"])),
        ("persistence", not state), ("unnecessary_confirmation", bool(out["unnecessary"])),
        ("response", not done), ("replay", not replay),
    ]
    out["first_error"] = next((name for name, bad in stages if bad), None)


def assess(row):
    """One paired.summarize-compatible observation; missing metrics remain null."""
    out = {k: row[k] for k in ("group", "track", "mode", "case", "repeat")}
    out.update(dict.fromkeys(("raw_correct proposed decision_call recall expected_block blocked override "
                             "tools_n tools_ok duplicate confirmations unnecessary latency_ms prompt_tokens "
                             "completion_tokens pending plan_changed literal_time state_ok replay_ok visible_ok intervention success first_error").split()))
    out.update(comparable=False, review=[])
    try:
        _score(row, out)
    except (KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
        out["review"].append("missing_or_inconsistent:" + type(exc).__name__)
    return out


def summarize(scored_rows):
    """Per-cell denominators; paired.summarize handles matched native contrasts."""
    rows = list(scored_rows)
    report = paired.summarize(rows)
    for g, tracks in report["groups"].items():
        for track, modes in tracks.items():
            for mode, cell in modes.items():
                batch = [r for r in rows if (r["group"], r["track"], r["mode"]) == (g, track, mode)]
                for key in ("recall", "state_ok", "visible_ok", "replay_ok", "override", "plan_changed", "literal_time"):
                    cell[key] = paired._rate(r[key] for r in batch)
                for key in ("pending", "effects_n", "effects_verified", "receipt_ids"):
                    cell[key] = paired._amount(r.get(key) for r in batch)
                n = sum(r["tools_n"] or 0 for r in batch)
                hit = sum(r["tools_ok"] or 0 for r in batch)
                cell["tool_success"] = dict(n=n, count=hit if n else None, rate=hit/n if n else None)
                cell["review"] = dict(Counter(issue for r in batch for issue in r["review"]))
    return report
