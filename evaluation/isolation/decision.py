"""Repeat an already delivered synthetic decision in the original adapter, with no host or tools."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from assess import _raw, _recall, assess
from cases import CASES
from experiment import collect, coverage
from wire import ActiveOnly, MODELS, URL, capture


def rejected_reads(row):
    """Supplement the frozen task score when retrieval ended before a final action plan."""
    calls = [q for q in row["transport"] if "actions" in q["fields"]]
    if not calls or row["group"] not in ("B", "D"):
        return None
    raw = [_raw(q) for q in calls]
    if not all(r and isinstance(r.get("read"), dict) and r["read"] and not r.get("actions") for r in raw):
        return None
    audits = [e["payload"] for e in row["after"]["events"] if e["kind"] == "audit.correct" and e["head"]]
    if len(audits) != 1:
        return None
    audit = audits[0]
    steps = [s for s in audit.get("found", []) if s.get("task") == "actions"]
    if [s.get("raw") for s in steps] != raw:
        return None
    codes = [(s.get("result") or {}).get("code") for s in steps]
    outcome = audit.get("outcome") or {}
    if (not all(codes) or codes[-1] in ("read", "ok") or codes[-1] != outcome.get("error")
            or codes[-1] != (audit.get("result") or {}).get("code") or outcome.get("effects") != []):
        return None
    seed = next(iter(row["before"]["current"].values()), None)
    return dict(recall=_recall(row["case"], calls, True, seed, row["input"]),
                steps=[dict(index=q["index"], resource=r["read"].get("resource"), code=c)
                       for q, r, c in zip(calls, raw, codes)])


def requested(row):
    """Never synthesize a missing prompt or silently replace it with a later retry."""
    if row["mode"] != "native" or row["input"] != CASES[row["case"]][0]:
        raise ValueError("native synthetic input required")
    score = assess(row)
    index = score["decision_call"]
    if index is None:
        reads = rejected_reads(row)
        if not reads:
            return None
        index = next(step["index"] for step in reads["steps"] if step["code"] not in ("read", "ok"))
    elif score["success"] is not False and score["first_error"] is None:
        return None
    call = row["transport"][index]
    if call["index"] != index or call.get("blocked") or call.get("error"):
        return None
    return call


def main(group, source, output):
    from local_helper.vision import Vision

    model = MODELS[group]
    if (not URL or os.environ.get("LH_TRIAL_ACTIVE") != model
            or Path(".env").exists() or Path(".git").exists()):
        raise ValueError("isolated export and active worker required")
    rows = [r for r in collect([Path(source)]) if r["group"] == group]
    coverage(rows)
    dest = Path(output)
    dest.mkdir(exist_ok=True)
    v = Vision(URL, model, transport=ActiveOnly(model))
    try:
        for row in rows:
            call = requested(row)
            if call is None:
                continue
            path = dest / f"{group}-{row['case']}-{row['repeat']}.json"
            body = call["body"]
            fingerprint = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            if path.exists():
                if json.loads(path.read_text())["request_sha256"] != fingerprint:
                    raise ValueError("evidence changed")
                continue
            trace = []
            sent = capture(trace, Vision._sent, 65536)
            list(sent(v, body, {}, None))
            result = dict(group=group, case=row["case"], repeat=row["repeat"], version=row["version"],
                          index=call["index"], request_sha256=fingerprint, response=trace[0])
            with path.open("x") as f:
                json.dump(result, f, ensure_ascii=False)
            print(path.stem, call["index"], trace[0]["ms"], flush=True)
    finally:
        v._http.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
