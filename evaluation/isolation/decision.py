"""Repeat an already delivered synthetic decision in the original adapter, with no host or tools."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from assess import assess
from cases import CASES
from experiment import collect, coverage
from wire import ActiveOnly, MODELS, URL, capture


def requested(row):
    """Never synthesize a missing prompt or silently replace it with a later retry."""
    if row["mode"] != "native" or row["input"] != CASES[row["case"]][0]:
        raise ValueError("native synthetic input required")
    score = assess(row)
    if score["success"] is not False and score["first_error"] is None:
        return None
    index = score["decision_call"]
    if index is None:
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
