"""Sync example: files that a program only adds lines to.

  python examples/collectors/append_only.py SESSION.jsonl [ANOTHER.jsonl ...]

Declaration
  Reads         JSONL files, one message per line: id, at, role, text; and `<file>.1` after a rotation
  Permission    read access to the folder that holds them
  Backfill      every line still in the file and in `<file>.1`, also on the first run
  Identity      `id` in the line. The byte offset is a position, not an identity: it changes when the file is replaced.
                The id is sent as it is or not at all: a line whose id is missing, null, empty, not text, not storable, or
                written more than once waits in `stuck` under its position
  Modification  a second line with the same `id` and a later `at` is a new version
  Deletion      none: lines that leave with a rotated file were not deleted, so nothing is sent.
                A line that was added and removed between two runs was never seen. If its file is gone, `lost` counts that,
                unless another file begins with the same bytes: then nothing shows it. After a run that found the file empty,
                every file does
  Time          `at` carries its own offset. If it is written more than once, none of the times is used: the line waits in `stuck`
  Cost          reads the whole file and the whole `<file>.1` on every run. Sends only the added lines; a file that was changed,
                or that is new after a rotation, is sent from the start
  Upstream      Example Assistant session log 1 (invented)

Bookmark  {"a.jsonl": {"offset": 812, "before": "5e0c…", "last": "m-9", "old": "77a1…", "stuck": {}, "lost": {…}, "down": {…}}}
  One entry per file. Every complete line before `offset` was accepted, is named in `stuck`, or is counted in `lost`.
  The key is the file's name. One that is empty or not storable cannot be a key: the run ends with an error before it sends
  anything, and only that error tells of it, not the status. Rename the file.
  `before` is a fingerprint of all bytes before `offset`. The position counts only while they are unchanged. The same id at
  the same place is no proof: other lines may be new. The key is the device token, of which the server keeps only a hash, so
  nobody can use the bookmark to test guesses about an erased text. With a new token nothing can be compared: every file is sent
  again from the start, what was already counted in `lost` and is still there is counted once more, and if there is a
  `<file>.1`, the file that was read counts as gone.
  `old` is the same fingerprint of the whole `<file>.1` that was read to its end, null if there was none. Only a rotation makes
  another one. As long as `<file>.1` is that one, nothing in it is sent or counted again. Any other one is read before the file,
  whatever the file begins with. If it begins with the bytes before `offset`, it is the file that was read and goes on from
  there. If not, that file is gone. After a rotation the file itself is a new one and is read from its start.
  `reading` is there only while the position is in `<file>.1`, and is the fingerprint of that whole `<file>.1`. If the next run
  does not find that one, the rest of it is gone.
  `last` is the id of the last readable line. It is asked only if the file was changed and not rotated: if the id is still there,
  the file counts as corrected and nothing as gone. After a rotation it proves nothing: a newer version of a line has the same id.
  `n` in `lost` must be a number. If the file at the bookmark is gone, how much more it held is not known: `n` grows by one,
  and `unknown: true` stands beside it from then on, also after later losses. Then neither `n` nor the `lost` that a run prints
  is the whole amount. `why` says the same in words, for people: a program asks `unknown`, and the words may change. Only an
  entry from before there was `unknown` is told by its words, and the next run that reads the file sets `unknown` in it.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterator

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

SOURCE, KIND = "mac:example-sessions", "session.message"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
UNKNOWN = "unknown and counted as one"


def lines(f: BinaryIO, offset: int, closed: bool) -> Iterator[tuple[int, bytes]]:
    """(byte offset, line) from `offset` on. A last line without a line break is still being written and waits for the
    next run, unless the file is closed: rotated away, so nothing will be added."""
    f.seek(offset)
    for line in f:
        if not line.endswith(b"\n") and not closed:
            return
        yield offset, line
        offset += len(line)


def fields(line: bytes) -> dict:
    """The line as it is written. Of a field written twice Python keeps the last value: `id` a, then xy would be xy. Here `id`
    and `at` hold all their values, as a tuple, which JSON itself never gives."""
    written: list[tuple[str, object]] = []

    def keep(pairs: list[tuple[str, object]]) -> dict:
        written[:] = pairs                                  # the line itself is complete after every object in it
        return dict(pairs)
    m = json.loads(line, object_pairs_hook=keep)
    values = {name: tuple(x for k, x in written if k == name) for name in ("id", "at")}
    return m | {name: x for name, x in values.items() if len(x) > 1}


def line_id(line: bytes) -> object:
    try:
        return fields(line)["id"]
    except (ValueError, KeyError, TypeError):
        return None


def id_fault(i: object) -> str | None:
    """Why this cannot name a record, without quoting it. Asked about the id as it was read: `storable` would make x NUL y
    the id of xy, and the server makes up an id for a record that has none."""
    if i is None or i == "":
        return "id is missing, null or empty"
    if isinstance(i, tuple):
        return "id is written more than once"
    if not isinstance(i, str):
        return f"id is {type(i).__name__}, not text"
    return "id has a NUL or half a surrogate pair" if storable(i) != i else None


def fault(m: dict) -> str | None:
    return id_fault(m["id"]) or ("at is written more than once" if isinstance(m["at"], tuple) else None)


def line_fault(line: bytes) -> str | None:
    """What is wrong with the id or the time of a line that was refused; None if it is something else."""
    try:
        return fault(fields(line))
    except (ValueError, KeyError, TypeError):
        return None


def record(line: bytes) -> dict:
    m = fields(line)
    if why := fault(m):
        raise ValueError(why)
    at = datetime.fromisoformat(m["at"])
    t = (at - EPOCH) // timedelta(milliseconds=1)
    return {"source": SOURCE, "kind": KIND, "ext_id": m["id"], "t_event_ms": t, "t_captured_ms": t,     # the same on every read
            "tz_offset_min": at.utcoffset() // timedelta(minutes=1), "payload": storable({"role": m["role"], "text": m["text"]})}


def fingerprint(f: BinaryIO, size: int, key: bytes) -> hmac.HMAC:
    """Of the first `size` bytes, or of the whole file if it is shorter."""
    mark = hmac.new(key, digestmod="sha256")
    f.seek(0)
    while size and (block := f.read(min(size, 1 << 20))):
        mark.update(block)
        size -= len(block)
    return mark


def resume(f: BinaryIO, state: dict, key: bytes) -> hmac.HMAC | None:
    """The fingerprint to go on with, if this file has the bytes before the bookmark. Every file has the first 0 bytes."""
    mark = fingerprint(f, state["offset"], key)
    return mark if not state["offset"] or mark.hexdigest() == state["before"] else None


def lose(state: dict, last: str, why: str, today: str, unknown: bool = False) -> None:
    """Counts one. `unknown`: it stands for a number of lines that nobody knows, and `why` says so."""
    before = state.get("lost", {})
    if before.get("unknown") and not unknown:
        unknown = True
        why += f"; and before that the file was replaced, and what is missing from the old one is {UNKNOWN}"
    state["lost"] = {"n": before.get("n", 0) + 1, "last": last, "why": why, "day": today, **({"unknown": True} if unknown else {})}


def restart(state: dict, finished: bool, today: str) -> dict:
    """The bookmark for a file read from its start. Counts what the old file held and may be gone. That includes every line in
    `stuck`: it had no id, so nothing shows whether it is still there. If it is, the new scan names it again."""
    state = dict(state)
    if not finished:
        why = f"the file was replaced; what the old one held after this is {UNKNOWN}"
        lose(state, f"after byte {state['offset']}", why, today, unknown=True)
    for place, why in state["stuck"].items():
        lose(state, place, why, today)
    return {"offset": 0, "stuck": {}, **{k: state[k] for k in ("old", "lost") if k in state}}


def has_last(f: BinaryIO, state: dict) -> bool:
    """Whether the last readable line is still in the file, in any version: it was corrected in place, not replaced."""
    return "last" in state and any(line_id(line) == state["last"] for _, line in lines(f, 0, False))


Page = tuple[list[tuple[int, dict]], dict]


def pages(path: str, state: dict, key: bytes, today: str) -> Iterator[Page]:
    """The next records with their offsets and the bookmark after them, page by page. The last page may be empty."""
    state = {"offset": 0, "stuck": {}, **{k: v for k, v in state.items() if k != "down"}}
    if UNKNOWN in state.get("lost", {}).get("why", ""):     # perhaps from before there was `unknown`; one that is there is kept
        state["lost"] = {"unknown": True, **state["lost"]}
    with open(path, "rb") as f, open(path + ".1", "rb") if os.path.exists(path + ".1") else nullcontext() as old:
        whole = fingerprint(old, sys.maxsize, key).hexdigest() if old else None
        if "old" not in state:                              # the first run, or a bookmark from before there was `old`
            if old and resume(f, state, key):               # `.1` may be unread, and all that was read is still here: start over
                state = restart({**state, "stuck": {}}, True, today)
            state["old"] = None
        if old and whole != state["old"]:                   # rotated since, or not read to its end: its lines come first
            mark = resume(old, state, key) if state.get("reading", whole) == whole else None
            if mark is None:                                # neither the file that was read nor the `.1` that was being read
                state, mark = restart(state, False, today), fingerprint(old, 0, key)
            for found, state in take(old, state, mark, whole, today):
                yield found, state
            state, mark = restart(state, True, today) | {"old": mark.hexdigest()}, fingerprint(f, 0, key)
        else:
            mark = None if "reading" in state else resume(f, state, key)
            if mark is None:                                # changed, or the position was in a `.1` that is gone
                state, mark = restart(state, "reading" not in state and has_last(f, state), today), fingerprint(f, 0, key)
        yield from take(f, state, mark, None, today)


def take(f: BinaryIO, state: dict, mark: hmac.HMAC, whole: str | None, today: str) -> Iterator[Page]:
    """`mark` is the fingerprint of the bytes before the bookmark. It is continued with each line, so no page reads them again.
    `whole` is that of all of `<file>.1`, if this is the one: it is closed, and the bookmark says that the position is in it."""
    found: list[tuple[int, dict]] = []
    state = {**state, "stuck": dict(state["stuck"])}
    for at, line in lines(f, state["offset"], whole is not None):
        if len(found) == PAGE:
            yield found, state
            found, state = [], {**state, "stuck": dict(state["stuck"])}     # the delivered bookmark stays as it is
        mark.update(line)
        state |= {"offset": at + len(line), "before": mark.hexdigest(), **({"reading": whole} if whole else {})}
        if line.strip():
            try:
                found.append((at, record(line)))
                state["last"] = found[-1][1]["ext_id"]
            except (ValueError, KeyError, TypeError) as e:
                state["stuck"][f"byte {at}"] = f"{line_fault(line) or type(e).__name__} (since {today})"
    yield found, state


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
    name, total = Path(path).name, {"new": 0, "same": 0, "refused": 0}
    if not name or storable(name) != name:                  # not even `down` could be kept under it
        raise SystemExit("the name of a log file is empty or not storable, so it cannot have a bookmark: rename the file")
    cursor = saved_bookmark(client.exchange([SOURCE]), SOURCE)      # raises if the source is withheld: that is not a first run
    unread = pages(path, cursor.get(name, {}), client.headers["Authorization"].encode(), today)
    while True:                                             # nothing added is still one batch: the bookmark, no records
        try:
            page = next(unread, None)
        except OSError as e:                                # missing, no permission: unreadable, not empty
            stop(client, cursor, name, f"cannot read the file: {type(e).__name__}", today)
        if page is None:
            break
        found, state = page
        cursor = {**cursor, name: state}                    # the other files' entries go back as they are
        receipt = deliver(client, found, cursor, state, today)
        total = {k: total[k] + receipt[k] for k in total}
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    for path in sys.argv[1:]:
        print(json.dumps({Path(path).name: sync(client, path, str(date.today()))}))
