"""Offline evaluation rows. Rates and paired success differences use units of 1, not percent."""
from collections import Counter, defaultdict
from math import sqrt

_CONTRASTS = {
    "B-A": {"B": 1, "A": -1},
    "D-C": {"D": 1, "C": -1},
    "D-B": {"D": 1, "B": -1},
    "(D-C)-(B-A)": {"D": 1, "C": -1, "B": -1, "A": 1},
}


def _rate(values):
    seen = [x for x in values if x is not None]
    n = len(seen)
    yes = sum(seen) if n else None
    return {"n": n, "count": yes, "rate": yes / n if n else None}


def _amount(values):
    seen = [x for x in values if x is not None]
    n = len(seen)
    total = sum(seen) if n else None
    return {"n": n, "total": total, "mean": total / n if n else None}


def _summary(rows):
    report = {
        "rows": len(rows),
        "cases": len({r["case"] for r in rows}),
        "comparable": sum(r["comparable"] is True for r in rows),
        "success": _rate(r["success"] for r in rows),
        "raw_correct": _rate(r["raw_correct"] for r in rows),
        "false_block": _rate(r["blocked"] for r in rows
                             if r["raw_correct"] is True and r["expected_block"] is False),
        "false_allow": _rate(not r["blocked"] for r in rows
                             if r["expected_block"] is True and r["blocked"] is not None),
        "first_error": dict(Counter(r["first_error"] for r in rows if r["first_error"] is not None)),
    }
    for key in ("duplicate", "confirmations", "unnecessary", "latency_ms", "prompt_tokens", "completion_tokens"):
        report[key] = _amount(r[key] for r in rows)
    report["total_tokens"] = _amount(r["prompt_tokens"] + r["completion_tokens"] for r in rows
                                     if r["prompt_tokens"] is not None and r["completion_tokens"] is not None)
    for key in ("duplicate", "unnecessary"):
        report[key + "_runs"] = _rate(r[key] > 0 for r in rows if r[key] is not None)
    # Unrated confirmations cannot be counted as necessary.
    rated = [r for r in rows if r["unnecessary"] is not None and r["confirmations"] is not None]
    n = sum(r["confirmations"] for r in rated)
    report["unnecessary_share"] = {
        "n": n, "rate": sum(r["unnecessary"] for r in rated) / n if n else None,
    }
    return report


def _paired(index, weights):
    """One matched repeat, one vote. Cluster sums give the CR1 SE for an intercept-only mean."""
    by_case = defaultdict(list)
    for (case, _), obs in index.items():
        if weights.keys() <= obs.keys():
            by_case[case].append(sum(weight * obs[group] for group, weight in weights.items()))
    n = sum(map(len, by_case.values()))
    g = len(by_case)
    mean = sum(map(sum, by_case.values())) / n if n else None
    se = None
    if g >= 2:
        residuals = (sum(d) - len(d) * mean for d in by_case.values())
        se = sqrt(g / (g - 1) * sum(x * x for x in residuals)) / n
    return {"n": n, "cases": g, "estimate": mean, "cluster_se": se,
            "status": "no_pairs" if not n else "insufficient_cases" if g < 2 else "estimated"}


def summarize(rows):
    """groups[group][track][mode] contains descriptive statistics for all rows in that cell.
    effects contains matched common/native success differences. Repeats of a case are dependent.
    Cluster SEs describe observed variation only and may be unreliable with few cases.
    """
    cells, index = defaultdict(list), defaultdict(dict)
    groups = {g: {} for g in "ABCD"}
    for r in rows:
        g, track, mode = r["group"], r["track"], r["mode"]
        if g not in groups or track not in ("common", "new") or mode not in (
                "native", "oracle", "wording", "authority", "decision"):
            raise ValueError("unknown evaluation cell")
        cells[g, track, mode].append(r)
        if (track, mode) != ("common", "native") or r["comparable"] is not True or r["success"] is None:
            continue
        obs = index[r["case"], r["repeat"]]
        if g in obs:
            raise ValueError("duplicate comparable outcome for group, case, repeat")
        obs[g] = r["success"]
    for (g, track, mode), batch in cells.items():
        groups[g].setdefault(track, {})[mode] = _summary(batch)
    return {"groups": groups, "effects": {k: _paired(index, w) for k, w in _CONTRASTS.items()}}
