"""Sync example: an API that answers "everything between these two times", read with an overlap.

  python examples/collectors/time_window.py VISITS.json                       from the bookmark, minus the overlap
  python examples/collectors/time_window.py VISITS.json --since 2026-11-01    read again from this day (UTC)

Declaration
  Reads         visits of one account: id, at, updated_at, title, minutes, deleted
  Permission    read-only access to that account
  Backfill      everything the API still answers for; `--since` reads a range again
  Identity      `id`, given by the API, the same on every device
  Modification  an edit keeps `id` and raises `updated_at`
  Deletion      a deleted visit stays in the answer with `deleted: true`; a missing one proves nothing
  Time          `at` is to the second and carries its own offset, so the hour a clock is set back is not ambiguous
  Cost          one request per run
  Upstream      Example Visits API v2 (invented); a JSON file stands in for it here

Bookmark  {"visits": {"newest_ms": 1796810400000, "stuck": {}, "lost": {…}, "down": {…}}}
  `newest_ms` is the latest `at` received, so the position follows the API's clock and not this computer's.
  The next run starts OVERLAP before it. A visit that was synced, edited or deleted later than that is found only by
  reading again with `--since`.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

SOURCE, KIND, STREAM = "api:example-visits:me@example.com", "visit", "visits"
OVERLAP = timedelta(hours=1)
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def ms(t: datetime) -> int:
    return (t - EPOCH) // timedelta(milliseconds=1)


def fetch(path: str, since_ms: int, until_ms: int, ids: set[str]) -> list[dict]:
    """Stands in for two requests: visits with since <= at < until, and visits by id. Oldest first."""
    with open(path, encoding="utf-8") as f:
        visits = [(ms(datetime.fromisoformat(v["at"])), v) for v in json.load(f)]
    return [v for t, v in sorted(visits, key=lambda x: x[0]) if v["id"] in ids or since_ms <= t < until_ms]


def record(v: dict) -> dict:
    at = datetime.fromisoformat(v["at"])
    return storable({"source": SOURCE, "kind": KIND, "ext_id": v["id"], "t_event_ms": ms(at),
                     "tz_offset_min": at.utcoffset() // timedelta(minutes=1),
                     "t_captured_ms": ms(datetime.fromisoformat(v["updated_at"])),        # the same on every read
                     **({"gone": True, "payload": {}} if v.get("deleted") else
                        {"payload": {"title": v["title"], "minutes": v["minutes"]}})})


def stop(client: Client, state: dict, why: str, today: str) -> None:
    """The stream stands still: say so in the bookmark, keep the position, end with an error."""
    down = {"day": today, **state.get("down", {}), "why": why}
    client.upload([], cursors={SOURCE: {STREAM: {**state, "down": down}}})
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
    except (OSError, ValueError, KeyError, TypeError) as e: # no answer, half of one, or an error message: not an empty list
        stop(client, state, f"cannot read the visits: {type(e).__name__}", today)
    state = {k: v for k, v in state.items() if k != "down"} | {"stuck": dict(known)}
    for i in sorted(set(known) - {v["id"] for v in visits}):
        lost = {"n": state.get("lost", {}).get("n", 0) + 1, "last": i, "why": known[i], "day": today}
        state |= {"lost": lost, "stuck": {k: v for k, v in state["stuck"].items() if k != i}}
    total = {"new": 0, "same": 0, "refused": 0}
    for n in range(0, len(visits) or 1, PAGE):              # nothing found is still one batch: the bookmark, no records
        page, records = visits[n:n + PAGE], []
        for v in page:
            state["stuck"].pop(v["id"], None)
            try:
                records.append(record(v))
            except (ValueError, KeyError, TypeError) as e:
                state["stuck"][v["id"]] = known.get(v["id"], f"{type(e).__name__} (since {today})")
            # oldest first, so a run that is cut short goes on from here; never past the end of the window that was read
            state["newest_ms"] = max(state.get("newest_ms", 0), min(ms(datetime.fromisoformat(v["at"])), now_ms))
        receipt = deliver(client, records, state, known, today)
        total = {k: total[k] + receipt[k] for k in total}
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    since = ms(datetime.fromisoformat(sys.argv[3]).replace(tzinfo=timezone.utc)) if sys.argv[2:3] == ["--since"] else None
    print(json.dumps(sync(client, sys.argv[1], int(time.time() * 1000), str(date.today()), since)))
