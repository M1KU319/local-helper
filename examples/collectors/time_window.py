"""Sync example: an API that answers "everything between these two times", read with an overlap.

  python examples/collectors/time_window.py VISITS.json                       from the bookmark, minus the overlap
  python examples/collectors/time_window.py VISITS.json --since 2026-11-01    read again from this day or time (UTC)

Declaration
  Reads         visits of one account: id, at, updated_at, title, minutes, deleted
  Permission    read-only access to that account
  Backfill      everything the API still answers for; `--since` reads a range again
  Identity      `id`, given by the API, the same on every device. It is sent as it is or not at all: a visit whose id is
                missing, null, empty, not text, not storable, or written more than once has no identity, and the run ends
                with an error
  Modification  an edit keeps `id` and raises `updated_at`. An answer has one row for a visit, the current one. If an id is on
                more than one row of an answer, also on two equal ones, nothing says which is current: none of them is used,
                nor their times, and the visit waits in `stuck` until an answer has one row for it. The others are delivered.
                A row with `id` written more than once counts for every id it gives, but none of them goes into `stuck` for it
  Deletion      a deleted visit stays in the answer with `deleted: true`; a missing one proves nothing. `false` or no
                `deleted` means it was not deleted. Any other value, also null, says neither, nor does one written more
                than once: the visit waits in `stuck`
  Time          `at` is to the second and carries its own offset, so the hour a clock is set back is not ambiguous. An `at` or
                `updated_at` that is missing, not a time, without an offset, or written more than once says nothing: no time
                zone is assumed and no value chosen, and the visit waits in `stuck`. Without a usable `at` nothing tells which
                range a visit belongs to, so it comes with every answer and does not move the position. If it has no usable id
                either, nothing could find it again: the run ends with an error before it sends anything
  Cost          one request per run
  Upstream      Example Visits API v2 (invented); a JSON file stands in for it here

Bookmark  {"visits": {"newest_ms": 1796810400000, "stuck": {}, "lost": {…}, "down": {…}, "backfill": {"at": 1796778060000, "down": {…}}}}
  `newest_ms` is the latest `at` received, so the position follows the API's clock and not this computer's.
  The next run starts OVERLAP before it. A visit that was synced, edited or deleted later than that is found only by
  reading again with `--since`.
  A visit without a usable id cannot be named in `stuck` or asked for again. The others are delivered, `newest_ms` does not
  pass it, and `down` says when it was, so every run reads it again until it is corrected. `last_ms` in `down` is the time of
  the newest one: a run that ends before it, because the clock was set back, does not remove `down`.
  If only `--since` reached it, the bookmark is already past it and goes on. `backfill` then keeps the time of the oldest one,
  and its `down` the reason and the `--since` to use after the correction. No other run removes it: only one that reads from
  that time or earlier up to where every run reads, delivers everything, and finds no such visit there.
  Both are written with the first batch and removed or moved on with the last one. After a run that was cut short, `backfill`
  begins no later than the first visit that was not delivered. If there is no `backfill`, before or now, a `--since` run that was
  cut short ends with an error and leaves no note of the part it did not deliver: start the same command again. It reads the whole
  range, and what was delivered is not stored twice.
  An answer that is not a list of objects is unreadable, not empty: it changes nothing but `down`, which then gives that reason
  and, after ALSO, the one about the visits. So does one with a visit that has neither a usable id nor a usable `at`. Anything
  else that is wrong with a visit concerns that visit alone.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import TextIO

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

SOURCE, KIND, STREAM = "api:example-visits:me@example.com", "visit", "visits"
OVERLAP = timedelta(hours=1)
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ALSO = "; and before that "
CONTROL = ("id", "at", "updated_at", "deleted")     # these decide what a visit is, where it belongs, and which version counts


def ms(t: datetime) -> int:
    return (t - EPOCH) // timedelta(milliseconds=1)


def read(f: TextIO) -> list[dict]:
    """The visits as they are written. Of a field written twice Python keeps the last value: `id` z, then x would be x, and
    `deleted` false, then true a deletion. Here a CONTROL field holds all its values, as a tuple, which JSON itself never gives."""
    twice: list[tuple[dict, list]] = []

    def keep(pairs: list[tuple[str, object]]) -> dict:
        v = dict(pairs)
        if len(v) < len(pairs):
            twice.append((v, pairs))
        return v
    visits = json.load(f, object_pairs_hook=keep)
    if not isinstance(visits, list) or not all(isinstance(v, dict) for v in visits):      # {} and "" have nothing in them either
        raise TypeError("not a list of visits")
    whole = {id(v) for v in visits}                         # an object inside a visit is content, whatever its fields are called
    for v, pairs in twice:
        for name in CONTROL if id(v) in whole else ():
            values = tuple(x for k, x in pairs if k == name)
            v |= {name: values} if len(values) > 1 else {}
    return visits


def names(v: dict) -> set[str]:
    """Every text the visit gives as its id: more than one if it is written twice."""
    i = v.get("id")
    return {x for x in (i if isinstance(i, tuple) else (i,)) if isinstance(x, str)}


def when(v: dict) -> int | None:
    """`at`, or None if it does not name one moment. Without an offset it could be any of a whole day."""
    try:
        return ms(datetime.fromisoformat(v["at"]))
    except (KeyError, TypeError, ValueError):
        return None


def fetch(path: str, since_ms: int, until_ms: int, ids: set[str]) -> list[dict]:
    """Stands in for two requests: visits with since <= at < until, and visits by id. A row that both find is given once. Oldest
    first. A visit without one time may belong to any range. It comes with every answer and before the others, so it is in `stuck`
    before the position moves."""
    with open(path, encoding="utf-8") as f:
        visits = [(when(v), v) for v in read(f)]
    visits.sort(key=lambda x: (x[0] is not None, x[0] or 0))
    return [v for t, v in visits if t is None or since_ms <= t < until_ms or names(v) & ids]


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


def at_fault(v: dict) -> str | None:
    if isinstance(v.get("at"), tuple):
        return "at is written more than once"
    return "at is missing or not a time with an offset" if when(v) is None else None


def fault(v: dict) -> str | None:
    """Why a visit with a usable id does not say when it was, which version it is, or whether it was deleted. The text "false"
    is true for Python."""
    if twice := [name for name in CONTROL if isinstance(v.get(name), tuple)]:
        return f"{twice[0]} is written more than once"
    gone = v.get("deleted", False)
    return at_fault(v) or (None if isinstance(gone, bool) else f"deleted is {type(gone).__name__}, not true or false")


def record(v: dict) -> dict:
    if why := id_fault(v["id"]) or fault(v):
        raise ValueError(why)
    at = datetime.fromisoformat(v["at"])
    return {"source": SOURCE, "kind": KIND, "ext_id": v["id"], "t_event_ms": ms(at),
            "tz_offset_min": at.utcoffset() // timedelta(minutes=1),
            "t_captured_ms": ms(datetime.fromisoformat(v["updated_at"])),        # the same on every read
            **({"gone": True, "payload": {}} if v.get("deleted") else
               {"payload": storable({"title": v["title"], "minutes": v["minutes"]})})}


def utc(t_ms: int) -> str:
    return (EPOCH + timedelta(milliseconds=t_ms)).isoformat()


def left_behind(before: dict, nameless: list[dict], since_ms: int, until_ms: int, live: int, today: str) -> dict:
    """`backfill` after this run: the oldest visit without a usable id that only `--since` finds again, because the live position is
    past it. The last one stands for every newer one up to `live`. Unless all of that was read now, it stays, or an older one
    takes its place. With the clock set back, a run can end before `live`, even before the visit itself."""
    first = next((v for v in nameless if since_ms <= when(v) < live), None)
    if before and (since_ms > before["at"] or until_ms < live) and (first is None or before["at"] < when(first)):
        return before
    if first is None:
        return {}
    why = f"without a usable id, use --since {utc(when(first))} after the correction: {id_fault(first.get('id'))}"
    return {"at": when(first), "down": {"day": today, **before.get("down", {}), "why": why}}


def from_earlier(b: dict, t_ms: int) -> dict:
    """`backfill` b, beginning at t_ms if that is older."""
    if t_ms >= b["at"]:
        return b
    return {"at": t_ms, "down": {**b["down"], "why": b["down"]["why"].replace(utc(b["at"]), utc(t_ms))}}


def stop(client: Client, state: dict, why: str, today: str) -> None:
    """Nothing could be used: say so in the bookmark, keep all the rest of it, end with an error."""
    down = state.get("down", {})
    also = ALSO + down["why"].split(ALSO)[-1] if "last_ms" in down else ""         # about visits that still wait: not over
    client.upload([], cursors={SOURCE: {STREAM: {**state, "down": {"day": today, **down, "why": why + also}}}})
    raise SystemExit(f"{STREAM}: {why}")


def deliver(client: Client, records: list[dict], state: dict, known: dict, today: str) -> dict:
    """One batch: records and bookmark take effect together. Refused records go to `stuck`, the others are sent again."""
    refused = {r["ext_id"]: "payload over 512 KiB" for r in records if payload_bytes(r["payload"]) > MAX_PAYLOAD_BYTES}
    while True:
        state["stuck"] |= {i: known.get(i, f"{why} (since {today})") for i, why in refused.items()}
        records = [r for r in records if r["ext_id"] not in refused]
        try:
            return client.upload(records, cursors={SOURCE: {STREAM: state}})
        except UploadError as e:
            bad = e.body.get("bad") if e.status == 422 and isinstance(e.body, dict) else None
            if not bad or bad[0]["line"] == 1:      # not about single records: nothing was stored, the bookmark did not move
                raise
            refused = {records[b["line"] - 2]["ext_id"]: b["error"] for b in bad}        # line 1 is the batch header


def sync(client: Client, path: str, now_ms: int, today: str, since_ms: int | None = None) -> dict:
    saved = saved_bookmark(client.exchange([SOURCE]), SOURCE)       # raises if the source is withheld: that is not a first run
    state = saved.get(STREAM, {})
    live = state["newest_ms"] - OVERLAP // timedelta(milliseconds=1) if "newest_ms" in state else 0
    since_ms = live if since_ms is None else min(since_ms, live)          # a later start would leave a gap behind the bookmark
    known = state.get("stuck", {})
    try:
        visits = fetch(path, since_ms, now_ms, set(known))
    except (OSError, ValueError, TypeError, RecursionError) as e:       # no answer, half of one, an error: not an empty list
        stop(client, state, f"cannot read the visits: {type(e).__name__}", today)
    # counted in the whole answer, before anything is taken out of it or put on a page: a row that names no visit for sure can still
    # be a newer version of one it gives the id of
    rows = Counter(i for v in visits for i in names(v))
    nameless = [v for v in visits if id_fault(v.get("id"))]
    visits = [v for v in visits if not id_fault(v.get("id"))]
    times = [when(v) for v in nameless]
    if None in times:                                       # no name to ask for and no time to go back to: no position is safe
        stop(client, state, f"cannot read the visits: one has no usable id, and its {at_fault(nameless[times.index(None)])}", today)
    held = [t for t in times if live <= t < now_ms]         # every run reads these again: the position never passes the first
    end = held[0] if held else now_ms
    down = state.get("down", {})
    last_ms = down.get("last_ms", 0)
    ahead = last_ms >= now_ms                               # the clock was set back: what `down` is about was not read now
    before = state.get("backfill", {})
    after = left_behind(before, nameless, since_ms, now_ms, live, today)
    why = f"{len(nameless)} without a usable id, the first at {times[0]}: {id_fault(nameless[0].get('id'))}" if nameless else ""
    if down:                                                # there is an answer again: the reason before that is left
        down = {**down, "why": down["why"].split(ALSO)[-1]}
    if held:
        down = {"day": today, **down, "why": why, "last_ms": max(last_ms, held[-1])}
    settled = down if ahead else down | {"last_ms": held[-1]} if held else {}          # `down` once everything is delivered
    pending = min((b for b in (after, before) if b), key=lambda b: b["at"], default={})
    # only an id that has a row of its own is new in `stuck`. From here on an id has one row: no page can undo what another one did
    state = {**state, "stuck": {v["id"]: f"id is on more than one row (since {today})" for v in visits if rows[v["id"]] > 1} | known}
    visits = [v for v in visits if rows[v["id"]] == 1]
    unseen = set() if nameless or after or ahead else set(known) - set(rows)        # a nameless one may be one of these
    for i in sorted(unseen):
        lost = {"n": state.get("lost", {}).get("n", 0) + 1, "last": i, "why": known[i], "day": today}
        state |= {"lost": lost, "stuck": {k: v for k, v in state["stuck"].items() if k != i}}
    total = {"new": 0, "same": 0, "refused": 0}
    for n in range(0, len(visits) or 1, PAGE):              # nothing found is still one batch: the bookmark, no records
        page, records = visits[n:n + PAGE], []
        for v in page:
            try:
                records.append(record(v))
                state["stuck"].pop(v["id"], None)
            except (ValueError, KeyError, TypeError) as e:
                state["stuck"].setdefault(v["id"], f"{fault(v) or type(e).__name__} (since {today})")
        # oldest first, so a run that is cut short goes on from the last one; never past the end of the window that was read
        if page and (t := when(page[-1])) is not None:
            state["newest_ms"] = max(state.get("newest_ms", 0), min(t, end))
        # the reports go with every batch. Until the last one, the older ones stay, and what is not delivered yet is part of them
        if n + PAGE < len(visits):
            t = max(since_ms, when(visits[n + PAGE]) or 0)          # one that was asked for by id can be older: `stuck` names it
            reports = {"down": down, "backfill": from_earlier(pending, t) if pending else {}}
        else:
            reports = {"down": settled, "backfill": after}
        state = {k: v for k, v in state.items() if k not in reports} | {k: v for k, v in reports.items() if v}
        receipt = deliver(client, records, state, known, today)
        total = {k: total[k] + receipt[k] for k in total}
    if nameless:
        raise SystemExit(f"{STREAM}: {why}")                # `down`, `backfill` or `stuck` names what is left
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    since = ms(datetime.fromisoformat(sys.argv[3]).replace(tzinfo=timezone.utc)) if sys.argv[2:3] == ["--since"] else None
    print(json.dumps(sync(client, sys.argv[1], int(time.time() * 1000), str(date.today()), since)))
