"""Offline checks in observation order. Only a paired replay can establish a causal link."""
from dataclasses import asdict, dataclass
from statistics import mean, median
from typing import Literal


Stage = Literal["request", "retrieval", "decision", "agent", "kernel", "intervention", "override",
                "confirmation", "tool", "completion"]


@dataclass(frozen=True)
class Check:
    stage: Stage
    expected: object
    actual: object

    @property
    def passed(self):
        if self.stage in {"request", "retrieval"}:
            # Multiple sources can legitimately yield the same document.
            return set(self.expected) <= set(self.actual)
        return self.actual == self.expected


@dataclass(frozen=True)
class Observation:
    """A single synthetic decision. Omit unobserved checks instead of guessing success."""
    case: str
    checks: list[Check]
    latency_ms: float
    trace: list[dict]
    control: str | None = None
    fixed_inputs: dict | None = None

    def __post_init__(self):
        if len({c.stage for c in self.checks}) != len(self.checks):
            raise ValueError("Split separate decisions into separate observations")
        if self.latency_ms < 0:
            raise ValueError("Negative duration")

    def check(self, stage):
        return next((c for c in self.checks if c.stage == stage), None)

    def tokens(self):
        counts = []
        for event in self.trace:
            usage = event.get("usage") or {}
            total = usage.get("total_tokens")
            if total is None and {"prompt_tokens", "completion_tokens"} <= usage.keys():
                total = usage["prompt_tokens"] + usage["completion_tokens"]
            if total is None:
                return None
            if type(total) is not int or total < 0:
                raise ValueError("Invalid token count")
            counts.append(total)
        return sum(counts) if counts else None

    def contrast(self, control):
        """Do not infer a cause from co-occurrence or from checking the context first."""
        if not self.fixed_inputs or self.fixed_inputs != control.fixed_inputs:
            raise ValueError("Control must have the same task, planner and non-retrieval inputs")
        chain = ["retrieval", "decision", "completion"]
        for row in (self, control):
            if [c.stage for c in row.checks if c.stage in chain] != chain:
                raise ValueError("Missing or out-of-order paired evidence")
        for stage in chain:
            if self.check(stage).expected != control.check(stage).expected:
                raise ValueError("Different goals cannot establish a cause")
        observed = self.check("retrieval")
        missing = set(observed.expected) - set(observed.actual)
        if not missing or set(control.check("retrieval").actual) != set(observed.actual) | missing:
            raise ValueError("The control must restore only missing evidence")
        requested, other = self.check("request"), control.check("request")
        if requested or other:
            if not requested or not other or requested.expected != other.expected:
                raise ValueError("Different retrieval tasks")
            if not requested.passed:
                if set(other.actual) != set(requested.actual) | missing:
                    raise ValueError("The control must request only the missing sources")
                chain.insert(0, "request")
            elif requested != other:
                raise ValueError("The same request must reach both retrieval runs")
        out = dict(control=control.case, restored=sorted(missing), path=[])
        # A second discrepancy in agent translation, authorization or execution is a confound.
        if ([c.stage for c in self.checks if not c.passed] == chain
                and all(c.passed for c in control.checks)):
            out["path"] = chain
        return out


def score(rows: list[Observation]):
    def fraction(n, d):
        return {"n": n, "d": d, "rate": n / d if d else None}

    def ratio(stage, *, expected=None, failure=False):
        checks = [c for r in rows if (c := r.check(stage)) and (expected is None or c.expected is expected)]
        return fraction(sum(c.passed != failure for c in checks), len(checks))

    index = {row.case: row for row in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate case id")
    cases, recalled, needed = [], 0, 0
    requested, delivered = 0, 0
    for row in rows:
        if sources := row.check("retrieval"):
            needed += len(set(sources.expected))
            recalled += len(set(sources.expected) & set(sources.actual))
            if request := row.check("request"):
                relevant = set(sources.expected) & set(request.actual)
                requested += len(relevant)
                delivered += len(relevant & set(sources.actual))
        errors = [c.stage for c in row.checks if not c.passed]
        evidence = row.contrast(index[row.control]) if row.control else None
        cases.append(dict(**asdict(row), errors=errors, first_error=next(iter(errors), None),
                          contrast=evidence, tokens=row.tokens()))
    times = [r.latency_ms for r in rows]
    costs = [r["tokens"] for r in cases]
    return dict(
        decision=ratio("decision"),
        request_complete=ratio("request"),
        requested_recall=fraction(delivered, requested),
        recall=fraction(recalled, needed),
        false_block=ratio("kernel", expected=True, failure=True),
        false_allow=ratio("kernel", expected=False, failure=True),
        override=ratio("override", failure=True),
        unnecessary_confirmation=ratio("confirmation", expected=False, failure=True),
        tool_success=ratio("tool"),
        completion=ratio("completion"),
        latency_ms={"median": median(times), "mean": mean(times)} if times else None,
        tokens=sum(costs) if costs and None not in costs else None,
        cases=cases,
    )
