"""Sync example: a folder that always shows the current state and nothing else.

  python examples/collectors/snapshot.py CARDS_FOLDER
  python examples/collectors/snapshot.py CARDS_FOLDER --replaced      the folder was replaced on purpose

Declaration
  Reads         every `*.json` contact card in a folder and its subfolders: name, phone, updated_at
  Permission    read access to the folder (macOS may ask for Files and Folders access)
  Backfill      the cards that exist now; earlier states and earlier deletions cannot be recovered
  Identity      the path inside the folder without `.json`, made of the address book's own ids. It outlives an erasure,
                so a folder named after people would need another identity. A moved card is a deletion and a new card
  Modification  a changed file is a new version; changes between two scans are seen once, in their last state
  Deletion      a card missing from a complete listing was deleted
  Time          `updated_at` in the card is the event time; the time of the scan orders the versions
  Cost          one listing per run, plus the files whose size or modification time changed
  Upstream      Example Contacts export 3 (invented)

Bookmark  {"cards": {"root": 123, "scan_ms": 1796810400000, "cards": {"c-1": [mtime_ns, size, t_event_ms]},
                     "stuck": {}, "lost": {…}, "down": {…}}}
  `cards` lists what the ledger holds as present. `root` is the folder's inode: an unmounted disk leaves an empty folder
  behind, and that is another folder, not an empty address book.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, storable

SOURCE, KIND, STREAM = "mac:example-contacts", "contact", "cards"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def scan(folder: str) -> dict[str, Path]:
    """Card id → file, from a complete listing. A subfolder that cannot be read raises OSError: without it the listing
    is partial, and its cards would look deleted. os.walk skips such a folder in silence unless `onerror` raises."""
    def fail(e: OSError) -> None:
        raise e
    files = [Path(root) / name for root, _, names in os.walk(folder, onerror=fail) for name in names if name.endswith(".json")]
    return {path.relative_to(folder).as_posix().removesuffix(".json"): path for path in files}


def record(card_id: str, raw: bytes, scan_ms: int) -> dict:
    card = json.loads(raw)
    at = datetime.fromisoformat(card["updated_at"])
    return storable({"source": SOURCE, "kind": KIND, "ext_id": card_id, "t_event_ms": (at - EPOCH) // timedelta(milliseconds=1),
                     "tz_offset_min": at.utcoffset() // timedelta(minutes=1), "t_captured_ms": scan_ms,
                     "payload": {"name": card["name"], "phone": card["phone"]}})


def stop(client: Client, state: dict, why: str, today: str) -> None:
    """The stream stands still: say so in the bookmark, keep the position, end with an error."""
    down = {"day": today, **state.get("down", {}), "why": why}
    client.upload([], cursors={SOURCE: {STREAM: {**state, "down": down}}})
    raise SystemExit(f"{STREAM}: {why}")


def deliver(client: Client, changes: list[tuple[dict, list | None]], state: dict, known: dict, today: str) -> dict:
    """One batch of (record, its new entry in `cards`, None when gone). Records and bookmark take effect together.
    Refused records go to `stuck`, keep their old entry, and the others are sent again."""
    refused = {r["ext_id"]: "payload over 512 KiB" for r, _ in changes if payload_bytes(r["payload"]) > MAX_PAYLOAD_BYTES}
    for r, _ in changes:                                    # leaves `stuck` with the batch that delivers it, not before
        state["stuck"].pop(r["ext_id"], None)
    while True:
        state["stuck"] |= {i: known.get(i, f"{why} (since {today})") for i, why in refused.items()}
        changes = [(r, entry) for r, entry in changes if r["ext_id"] not in refused]
        cards = {i: entry for i, entry in (state["cards"] | {r["ext_id"]: entry for r, entry in changes}).items() if entry}
        try:
            receipt = client.upload([r for r, _ in changes], cursors={SOURCE: {STREAM: {**state, "cards": cards}}})
            state["cards"] = cards
            return receipt
        except UploadError as e:
            bad = e.body.get("bad") if e.status == 422 and isinstance(e.body, dict) else None
            if not bad or bad[0]["line"] == 1:      # not about single records: nothing was stored, the bookmark did not move
                raise
            refused = {changes[b["line"] - 2][0]["ext_id"]: b["error"] for b in bad}        # line 1 is the batch header


def sync(client: Client, folder: str, now_ms: int, today: str, replaced: bool = False) -> dict:
    saved = (client.exchange([SOURCE])["sources"][SOURCE] or {}).get("cursor") or {}
    state = saved.get(STREAM, {})
    try:
        root, found, after = os.stat(folder).st_ino, scan(folder), os.stat(folder).st_ino
    except OSError as e:                                    # missing, locked, no permission: unreadable, not empty
        stop(client, state, f"cannot list the folder: {type(e).__name__}", today)
    if root != after or state.get("root", root) != root and not replaced:
        stop(client, state, "this is not the folder read before: a disk is not mounted, or the folder was replaced", today)
    known, cards = state.get("stuck", {}), state.get("cards", {})
    scan_ms = max(now_ms, state.get("scan_ms", 0) + 1)      # a clock set back must not put this scan before the last one
    state = {k: v for k, v in state.items() if k != "down"} | {"root": root, "scan_ms": scan_ms, "cards": cards,
                                                                "stuck": {i: why for i, why in known.items() if i in found or i in cards}}

    changes: list[tuple[dict, list | None]] = []
    for card_id, path in sorted(found.items()):
        try:
            st = path.stat()                                # before reading: a write in between is seen by the next scan
            if cards.get(card_id, [])[:2] == [st.st_mtime_ns, st.st_size]:        # the ledger has this one
                state["stuck"].pop(card_id, None)
                continue
            rec = record(card_id, path.read_bytes(), scan_ms)
        except (OSError, ValueError, KeyError, TypeError) as e:       # listed, so it exists: this one is unreadable, not gone
            state["stuck"][card_id] = known.get(card_id, f"{type(e).__name__} (since {today})")
        else:
            changes.append((rec, [st.st_mtime_ns, st.st_size, rec["t_event_ms"]]))
    for card_id in sorted(cards.keys() - found.keys()):
        changes.append(({"source": SOURCE, "kind": KIND, "ext_id": card_id, "t_event_ms": cards[card_id][2],
                         "t_captured_ms": scan_ms, "gone": True, "payload": {}}, None))
    for card_id in sorted(known.keys() - found.keys() - cards.keys()):          # never delivered, and now it is gone
        state["lost"] = {"n": state.get("lost", {}).get("n", 0) + 1, "last": card_id, "why": known[card_id], "day": today}

    total = {"new": 0, "same": 0, "refused": 0}
    for n in range(0, len(changes) or 1, PAGE):             # nothing changed is still one batch: the bookmark, no records
        receipt = deliver(client, changes[n:n + PAGE], state, known, today)
        total = {k: total[k] + receipt[k] for k in total}
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


if __name__ == "__main__":
    client = Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"])
    print(json.dumps(sync(client, sys.argv[1], int(time.time() * 1000), str(date.today()), "--replaced" in sys.argv[2:])))
