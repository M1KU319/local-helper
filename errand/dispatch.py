"""PreToolUse issues one capability into the host's replacement input.

The interactive host dispatches that input only on allow or after approval. The
model cannot present its own ticket to the hook. A pending log row alone grants
nothing. Like the browser and gate logs, all state lives only in the private run.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from . import sites, submission
else:
    import sites
    import submission

INPUTS = {"open": {"url"}, "fill": {"ref", "value", "basis", "source"}, "click": {"ref"}, "ask_expert": {"question"}, "pause_submission": set(), "keep_empty": {"ref"}}
LIFETIME_MS = 15 * 60_000


def begin(run: Path, session: str) -> None:
    (run / "turn.json").write_text(json.dumps(dict(session=session, epoch=secrets.token_hex(16))))


def context(run: Path) -> str:
    """A new prompt, site permission or new evidence invalidates a pending operation."""
    h = hashlib.sha256(str(run.resolve()).encode())
    for name in ("turn.json", "submission.json", "controls.json", "said.jsonl", "hosts.jsonl", "facts.jsonl", "marks.json"):
        p = run / name
        if p.exists():
            h.update(name.encode())
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def target(st: dict, ref: str) -> str:
    action = st["items"][ref]
    view = [st["url"], st["look"], st.get("content"), action]
    if action.get("plan") or action.get("form"):
        # Bind the visible checklist as well as the per-control commitments on the submitter.
        view.extend((st["items"], st["seen"], st["filled"]))
    return digest(view)


def resource(st: dict, ref: str) -> str:
    """Host-visible endpoint, independent of session, DOM ref and private query parameters."""
    item = st["items"][ref]
    path = (item.get("form") or {}).get("path") or item.get("path") or st["url"]
    return digest([item["targetOrigin"], urlsplit(path).path or "/"])


def pending(run: Path, st: dict, ref: str) -> Path:
    # ./do and the injected host share an account-private directory. Standalone
    # single-task drivers without an account root still retain their own guard.
    directory = run.parent / ".submissions"
    root = directory if directory.is_dir() else run
    return root / (resource(st, ref) + ".unresolved")


def reserve(run: Path, view: dict, row: dict) -> None:
    """Both entry points use this same exclusive guard, including on transport loss."""
    if row["tool"] != "click":
        return
    ref = row["input"]["ref"]
    marker = pending(run, view, ref)
    if not row.get("risk"):
        if not view["items"][ref].get("href") and marker.exists():
            raise ValueError
        return
    try:
        with marker.open("x") as f:
            f.write(row["dispatch"])
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        if marker.read_text() != row["dispatch"]:
            raise


@dataclass(frozen=True)
class PostReceipt:
    """Private host evidence from the provider, never a tool argument or a page verdict."""
    session: str
    step: str
    ref: str
    endpoint: str
    dispatch: str
    target: str


def reconcile_post(run: Path, view: dict, read: Callable[[], PostReceipt | None]) -> bool:
    """Release only a consumed native POST backed by an independent exact receipt.

    The host adapter authenticates the provider, matches the delivered parameters
    and returns a receipt for this operation. Never expose this method to MCP.
    """
    try:
        proof = read()
        if not isinstance(proof, PostReceipt) or json.loads((run / "turn.json").read_text())["session"] != proof.session:
            return False

        def matching(name):
            return [r for line in (run / name).read_text().splitlines()
                    if (r := json.loads(line))["id"] == proof.step]

        row, = matching("gate.jsonl")
        done, = matching("after.jsonl")
        if (row["session"] != proof.session or row["tool"] != "click" or row["input"] != {"ref": proof.ref}
                or row["decision"] != "ask" or not row["form_post"] or not row["risk"]
                or row["dispatch"] != proof.dispatch or row["target"] != proof.target
                or target(view, proof.ref) != proof.target or not (run / (proof.dispatch + ".used")).is_file()
                or any(key in done for key in ("failed", "refused", "unverified"))):
            return False
        item = view["items"][proof.ref]
        endpoint = item["targetOrigin"] + (item["form"].get("path") or urlsplit(view["url"]).path or "/")
        if (item.get("plan") or {}).get("address"):
            endpoint = sites.destination(item)
        if proof.endpoint != endpoint or item["form"]["method"] != "post":
            return False
        marker = pending(run, view, proof.ref)
        with marker.open() as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            if locked.read() != proof.dispatch or not os.path.samefile(locked.fileno(), marker):
                return False
            marker.unlink()
        return True
    except (OSError, KeyError, TypeError, ValueError):
        return False


def issue(row: dict, source: str, st: dict) -> dict:
    """Store only the digest. Do not put the dispatch secret in filled, the ledger or the tool result."""
    token = secrets.token_hex(32)
    row.update(context=source, expires=row["t_ms"] + LIFETIME_MS)
    if row["tool"] in ("click", "fill", "keep_empty"):
        row["target"] = target(st, row["input"]["ref"])
    row["dispatch"] = digest([token, row])
    return {**row["input"], "_dispatch": token}


def live(run: Path, row: dict) -> bool:
    clock = time.time_ns() // 1_000_000
    if not row.get("dispatch") or not row["t_ms"] <= clock < row["expires"] or row["context"] != context(run):
        return False
    if json.loads((run / "turn.json").read_text())["session"] != row["session"]:
        return False
    done = run / "after.jsonl"
    return not done.exists() or all(json.loads(line)["id"] != row["id"] for line in done.read_text().splitlines())


def dispatched(run: Path, row: dict) -> bool:
    return live(run, row) and (run / (row["dispatch"] + ".used")).is_file()


def claim(run: Path, tool: str, args: dict, view: dict) -> dict:
    """Check exact args, current evidence, current browser snapshot and exclusive use before a tool action."""
    token = args.get("_dispatch")
    if not isinstance(token, str) or not token or args.keys() != INPUTS[tool] | {"_dispatch"}:
        raise ValueError
    supplied = {k: args[k] for k in INPUTS[tool]}
    rows = map(json.loads, reversed((run / "gate.jsonl").read_text().splitlines()))
    row = next(x for x in rows if x["tool"] == tool and x["input"] == supplied)
    unsigned = {k: v for k, v in row.items() if k != "dispatch"}
    if row["decision"] not in ("allow", "ask") or row["dispatch"] != digest([token, unsigned]) or not live(run, row):
        raise ValueError
    if tool in ("click", "fill", "keep_empty") and row["target"] != target(view, args["ref"]):
        raise ValueError
    used = run / (row["dispatch"] + ".used")
    if tool == "click":
        with (run / "submission.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            # Native GET and POST both submit. A non-form click must have an
            # explicit navigation decision to remain eligible during a hold.
            item = view["items"][args["ref"]]
            navigation = not item.get("form") and row.get("submits") is False
            if not live(run, row) or not navigation and submission.held(run):
                raise ValueError
            # Reserve before the browser acts. A click receipt or a page change
            # cannot establish whether a server committed this change.
            reserve(run, view, row)
            used.touch(mode=0o600, exist_ok=False)
    else:
        used.touch(mode=0o600, exist_ok=False)
    return row


if __name__ == "__main__":
    try:
        print(claim(Path(os.environ["ERRAND_RUN"]), **json.load(sys.stdin))["dispatch"])
    except (KeyError, TypeError, ValueError, OSError, StopIteration):
        sys.exit(1)
