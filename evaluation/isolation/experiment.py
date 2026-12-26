"""Plan a paired experiment, inspect a worker read-only or summarize synthetic exports.

Planning and analysis are offline. The 'probe' command only calls /models and /status.
No command here starts a worker, switches a model or handles a service credential.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import random

import httpx
import assess
from cases import CASES, NEW
from wire import MODELS, URL, inventory, status

SEED = 261227
REPEATS = 2
LEGACY = "7292db19420b0539579c2425507d793b67c178a6"
CURRENT = "b68e36306bfe58cf0578686a750606ed0431452a"
MOCK_MODES = ("oracle", "wording", "authority")


def schedule(models, repeats=REPEATS):
    rng = random.Random(SEED)
    groups = [g for g, model in MODELS.items() if model in models]
    jobs = []
    for n in range(repeats):
        cases = list(CASES)
        rng.shuffle(cases)
        for case in cases:
            arms = [g for g in groups if case not in NEW or g in "BD"]
            rng.shuffle(arms)
            jobs.extend(dict(group=g, case=case, repeat=n) for g in arms)
    return jobs


def availability():
    if not URL:
        raise ValueError("LH_TRIAL_URL is required for probe")
    out = {"time": datetime.now(timezone.utc).isoformat(), "models": [], "ready": []}
    with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as client:
        for key, read in (("models", inventory), ("status", status)):
            try:
                out[key] = read(client)
            except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
                out[key + "_error"] = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    out[key + "_http"] = exc.response.status_code
                elif isinstance(exc, httpx.TransportError):
                    out[key + "_detail"] = str(exc)[:120]
    s = out.get("status")
    if s and s["loaded"] and not s["moving"] and not s["busy"]:
        out["ready"] = [m["id"] for m in out["models"] if m["id"] == s["model"]]
    return out


def collect(paths):
    for path in paths:
        if path.is_dir():
            archives = sorted(path.glob("*.jsonl.gz"))
            if archives:
                yield from collect(archives)
            else:
                for p in sorted(path.glob("*.json")):
                    yield json.loads(p.read_text())
        else:
            with gzip.open(path, "rt") as f:
                for line in f:
                    yield json.loads(line)


def coverage(rows):
    """A partial experiment never acquires zero-valued outcomes for missing cases."""
    expected = {(job["group"], "native", job["case"], job["repeat"])
                for job in schedule(MODELS.values())}
    mock = {(group, mode, case, 0) for group in "AB" for mode in MOCK_MODES
            for case in CASES if case not in NEW or group == "B"}
    seen = set()
    for r in rows:
        g = r["group"]
        cell = g, r["mode"], r["case"], r["repeat"]
        if cell in seen or cell not in expected | mock:
            raise ValueError("duplicate or unexpected cell")
        seen.add(cell)
        if r["version"] != (LEGACY if g in "AC" else CURRENT):
            raise ValueError("wrong checkout")
        if cell in mock:
            if r["backend"] != "synthetic" or r["requested_model"] is not None:
                raise ValueError("unexpected backend")
            continue
        if (r["backend"] != "Basalt" or r["requested_model"] != MODELS[g] or
                any(t["body"]["model"] != MODELS[g] for t in r["transport"])):
            raise ValueError("model mismatch")
    def count(plan):
        return dict(expected=len(plan), present=len(plan & seen), complete=plan <= seen,
                    missing=dict(Counter(x[0] for x in sorted(plan - seen))))
    return dict(native=count(expected), mock=count(mock))


def report(records):
    rows = list(records)
    checked = coverage(rows)
    scores = list(map(assess.assess, rows))
    return {"versions": {"legacy": LEGACY, "current": CURRENT}, "coverage": checked,
            **assess.summarize(scores), "trials": scores}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(required=True, dest="command")
    sub.add_parser("probe")
    sub.add_parser("schedule")
    sub.add_parser("report").add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    if args.command == "probe":
        result = availability()
    elif args.command == "report":
        result = report(collect(args.paths))
    else:
        result = schedule(set(MODELS.values()))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
