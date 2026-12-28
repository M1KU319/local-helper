"""Sync example: files that a program only adds lines to.

  python examples/collectors/append_only.py SESSION.jsonl [ANOTHER.jsonl ...]

Declaration
  Reads         JSONL files, one message per line: id, at, role, text; and `<file>.1` after a rotation
  Permission    read access to the folder that holds them
  Backfill      every line still in the file
  Identity      `id` in the line. The byte offset is a position, not an identity: it changes when the file is replaced
  Modification  a second line with the same `id` and a later `at` is a new version
  Deletion      none: lines that leave with a rotated file were not deleted, so nothing is sent
  Time          `at` carries its own offset
  Cost          reads only the added bytes; a replaced file is read again from the start
  Upstream      Example Assistant session log 1 (invented)

Bookmark  {"a.jsonl": {"offset": 812, "last": {"at": 640, "id": "m-9"}, "stuck": {}, "lost": {…}, "down": {…}}}
  One entry per file. Every complete line before `offset` was accepted, is named in `stuck`, or is counted in `lost`.
  `last` is the last readable line. If byte `at` no longer starts the line with that `id`, the file was replaced.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterator

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, storable

SOURCE, KIND = "mac:example-sessions", "session.message"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def lines(f: BinaryIO, offset: int, closed: bool) -> Iterator[tuple[int, bytes]]:
    """(byte offset, line) from `offset` on. A last line without a line break is still being written and waits for the
    next run, unless the file is closed: rotated away, so nothing will be added."""
    f.seek(offset)
    for line in f:
        if not line.endswith(b"\n") and not closed:
            return
        yield offset, line
        offset += len(line)


def line_id(line: bytes) -> str | None:
    try:
        return json.loads(line)["id"]
    except (ValueError, KeyError, TypeError):
        return None


def record(line: bytes) -> dict:
    m = json.loads(line)
    if not isinstance(m["id"], str) or not m["id"]:
        raise ValueError("no id")
    at = datetime.fromisoformat(m["at"])
    t = (at - EPOCH) // timedelta(milliseconds=1)
    return storable({"source": SOURCE, "kind": KIND, "ext_id": m["id"], "t_event_ms": t, "t_captured_ms": t,     # the same on every read
                     "tz_offset_min": at.utcoffset() // timedelta(minutes=1), "payload": {"role": m["role"], "text": m["text"]}})


def holds(f: BinaryIO, state: dict) -> bool:
    """This is the file the bookmark was made in: it is long enough, and `last` is where it was."""
    if os.fstat(f.fileno()).st_size < state["offset"]:
        return False
    f.seek(state["last"]["at"])
    return line_id(f.readline()) == state["last"]["id"]


def lose(state: dict, last: str, why: str, today: str) -> None:
    state["lost"] = {"n": state.get("lost", {}).get("n", 0) + 1, "last": last, "why": why, "day": today}


def restart(f: BinaryIO, state: dict, finished: bool, today: str) -> dict:
    """The bookmark for a file read from its start. Counts what the old file held and nobody can read any more."""
    if not finished and all(line_id(line) != state["last"]["id"] for _, line in lines(f, 0, False)):
        lose(state, f"after byte {state['offset']}", "the file was replaced; what was added to the old one after this is unknown and counted as one", today)
    for place, why in state["stuck"].items():
        lose(state, place, why, today)
    return {"offset": 0, "stuck": {}, **({"lost": state["lost"]} if "lost" in state else {})}


def page(path: str, state: dict, today: str) -> tuple[list[tuple[int, dict]], dict, bool]:
    """The next records with their offsets, the bookmark after them, and whether there may be more. Changes nothing."""
    state = {"offset": 0, "stuck": {}, **{k: v for k, v in state.items() if k != "down"}}
    state["stuck"] = dict(state["stuck"])
    with open(path, "rb") as f:
        if "last" not in state:                             # first run, or not one readable line yet
            return take(f, {**state, "offset": 0, "stuck": {}}, False, today)
        if holds(f, state):
            return take(f, state, False, today)
        finished = False
        if os.path.exists(path + ".1"):
            with open(path + ".1", "rb") as old:
                if holds(old, state):                       # rotated: its unread lines come first
                    finished = os.fstat(old.fileno()).st_size == state["offset"]
                    if not finished:
                        return *take(old, state, True, today)[:2], True
        return take(f, restart(f, state, finished, today), False, today)


def take(f: BinaryIO, state: dict, closed: bool, today: str) -> tuple[list[tuple[int, dict]], dict, bool]:
    found: list[tuple[int, dict]] = []
    for at, line in lines(f, state["offset"], closed):
        if len(found) == PAGE:
            return found, state, True
        state["offset"] = at + len(line)
        if line.strip():
            try:
                found.append((at, record(line)))
                state["last"] = {"at": at, "id": line_id(line)}
            except (ValueError, KeyError, TypeError) as e:
                state["stuck"][f"byte {at}"] = f"{type(e).__name__} (since {today})"
    return found, state, False


def stop(client: Client, cursor: dict, name: str, why: str, today: str) -> None:
    """The stream stands still: say so in the bookmark, keep the position, end with an error."""
    state = cursor.get(name, {})
    down = {"day": today, **state.get("down", {}), "why": why}
    client.upload([], cursors={SOURCE: {**cursor, name: {**state, "down": down}}})
    raise SystemExit(f"{name}: {why}")


def deliver(client: Client, found: list[tuple[int, dict]], cursor: dict, state: dict, today: str) -> dict:
    """One batch: records and bookmark take effect together. Refused lines go to `stuck`, the others are sent again.
    A written line never changes, so a refused one is listed and not tried again."""
    refused = {at: "payload over 512 KiB" for at, r in found if payload_bytes(r["payload"]) > MAX_PAYLOAD_BYTES}
    while True:
        state["stuck"] |= {f"byte {at}": f"{why} (since {today})" for at, why in refused.items()}
        found = [(at, r) for at, r in found if at not in refused]
        try:
            return client.upload([r for _, r in found], cursors={SOURCE: cursor})
        except UploadError as e:
            bad = e.body.get("bad") if e.status == 422 and isinstance(e.body, dict) else None
            if not bad or bad[0]["line"] == 1:      # not about single records: nothing was stored, the bookmark did not move
                raise
            refused = {found[b["line"] - 2][0]: b["error"] for b in bad}        # line 1 is the batch header


def sync(client: Client, path: str, today: str) -> dict:
    cursor = (client.exchange([SOURCE])["sources"][SOURCE] or {}).get("cursor") or {}
    name, more, total = Path(path).name, True, {"new": 0, "same": 0, "refused": 0}
    while more:                                             # nothing added is still one batch: the bookmark, no records
        try:
            found, state, more = page(path, cursor.get(name, {}), today)
        except OSError as e:                                # missing, no permission: unreadable, not empty
            stop(client, cursor, name, f"cannot read the file: {type(e).__name__}", today)
        cursor = {**cursor, name: state}                    # the other files' entries go back as they are
        receipt = deliver(client, found, cursor, state, today)
        total = {k: total[k] + receipt[k] for k in total}
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    for path in sys.argv[1:]:
        print(json.dumps({Path(path).name: sync(client, path, str(date.today()))}))
