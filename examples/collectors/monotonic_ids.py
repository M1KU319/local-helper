"""Sync example: a table whose rows are only added and get an increasing id.

  python examples/collectors/monotonic_ids.py TASKS.sqlite

Declaration
  Reads         table `tasks` of one SQLite file: id, done_ms, tz_offset_min, title
  Permission    read access to that file
  Backfill      every row the app still holds; the app purges its oldest rows
  Identity      `id` (AUTOINCREMENT), never reused within one library
  Modification  none: a row does not change once written
  Deletion      a purge frees space and says nothing about the task, so nothing is sent
  Time          done_ms is UTC; tz_offset_min is the local offset at that moment
  Cost          one indexed query per 100 rows, no network
  Upstream      Example Tasks 1.x (invented)

Bookmark  {"tasks": {"id": 57, "done_ms": 1796810400000, "stuck": {}, "lost": {…}, "down": {…}}}
  Every id up to `id` was accepted, is named in `stuck`, or is counted in `lost`.
  `done_ms` is the time in row `id`. Another time in that row means the ids started again.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

SOURCE, KIND, STREAM = "mac:example-tasks", "task.done", "tasks"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch


def read(path: str, state: dict) -> tuple[int, int, list[sqlite3.Row]]:
    """One consistent read: the highest id ever issued, the oldest id still held, and the rows to look at: the row
    at the bookmark, the rows in `stuck`, and the next page."""
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        db.row_factory = sqlite3.Row
        db.text_factory = lambda b: b.decode("utf-8", "replace")
        db.execute("BEGIN")
        issued = db.execute("SELECT max(seq) FROM sqlite_sequence WHERE name = 'tasks'").fetchone()[0] or 0
        oldest = db.execute("SELECT min(id) FROM tasks").fetchone()[0] or issued + 1
        at = state.get("id", oldest - 1)
        rows = db.execute(
            "SELECT id, done_ms, tz_offset_min, CAST(title AS TEXT) AS title FROM tasks WHERE id = ?1"
            " OR id IN (SELECT value FROM json_each(?2)) OR id IN (SELECT id FROM tasks WHERE id > ?1 ORDER BY id LIMIT ?3)"
            " ORDER BY id", (at, json.dumps([int(i) for i in state.get("stuck", {})]), PAGE)).fetchall()
        return issued, oldest, rows
    finally:
        db.close()


def done_ms(row: sqlite3.Row) -> int | None:
    return row["done_ms"] if isinstance(row["done_ms"], int) else None


def record(row: sqlite3.Row) -> dict:
    """A row without a usable time is sent without one: the server refuses that line, and the row goes to `stuck`."""
    return storable({"source": SOURCE, "kind": KIND, "ext_id": str(row["id"]), "t_event_ms": done_ms(row),
                     "t_captured_ms": done_ms(row), "tz_offset_min": row["tz_offset_min"], "payload": {"title": row["title"]}})


def restarted(state: dict, issued: int, rows: list[sqlite3.Row]) -> bool:
    """The bookmark belongs to another library: fewer ids were issued than were read, or row `id` holds another time."""
    here = [done_ms(r) for r in rows if r["id"] == state["id"]]
    return issued < state["id"] or state["done_ms"] is not None and here not in ([], [state["done_ms"]])


def lose(state: dict, n: int, last: int, why: str, today: str) -> None:
    state["lost"] = {"n": state.get("lost", {}).get("n", 0) + n, "last": last, "why": why, "day": today}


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


def sync(client: Client, path: str, today: str) -> dict:
    saved = saved_bookmark(client.exchange([SOURCE]), SOURCE)       # raises if the source is withheld: that is not a first run
    state = saved.get(STREAM, {})
    total = {"new": 0, "same": 0, "refused": 0}
    while True:
        try:
            issued, oldest, rows = read(path, state)
        except sqlite3.Error as e:                          # locked, missing, not a database: unreadable, not empty
            stop(client, state, f"cannot read the library: {e}", today)
        if "id" in state and restarted(state, issued, rows):
            stop(client, state, "the ids started again: this is another library, deliver it under another source name", today)
        known = state.get("stuck", {})
        state = {**state, "stuck": {}}
        state.pop("down", None)
        if "id" not in state:                               # first run: rows purged before it were never ours to deliver
            state |= {"id": oldest - 1, "done_ms": None}
        if oldest > state["id"] + 1:                        # an upper bound: some of these ids may never have been used
            lose(state, oldest - 1 - state["id"], oldest - 1, "purged by the app before they were read", today)
            state |= {"id": oldest - 1, "done_ms": None}
        for i in sorted(set(known) - {str(r["id"]) for r in rows}, key=int):
            lose(state, 1, int(i), known[i], today)         # was in `stuck`, then purged
        new = [r for r in rows if r["id"] > state["id"]]
        records = [record(r) for r in rows if str(r["id"]) in known or r["id"] > state["id"]]
        if new:
            state |= {"id": new[-1]["id"], "done_ms": done_ms(new[-1])}
        receipt = deliver(client, records, state, known, today)
        total = {k: total[k] + receipt[k] for k in total}
        if len(new) < PAGE:
            return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    print(json.dumps(sync(client, sys.argv[1], str(date.today()))))
