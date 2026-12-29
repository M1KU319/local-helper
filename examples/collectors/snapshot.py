"""Sync example: a folder that always shows the current state and nothing else.

  python examples/collectors/snapshot.py CARDS_FOLDER
  python examples/collectors/snapshot.py CARDS_FOLDER --replaced      the folder was replaced on purpose

Declaration
  Reads         every `*.json` contact card in a folder and its subfolders: name, phone, updated_at
  Permission    read access to the folder (macOS may ask for Files and Folders access)
  Backfill      the cards that exist now; earlier states and earlier deletions cannot be recovered
  Identity      the path inside the folder without `.json`, made of the address book's own ids. It outlives an erasure,
                so a folder named after people would need another identity. A moved card is a deletion and a new card.
                A file directly in the folder that is named only `.json` has no identity, nor has one whose path is not
                storable, such as a name that is not UTF-8: the run stops until it is renamed
  Modification  a card with other content is a new version. The content itself is compared: a file can change and keep its
                size and modification time. Changes between two scans are seen once, in their last state
  Deletion      a card missing from a complete listing was deleted. A listing with a link in it, or with anything else that is
                neither a file nor a folder, is not complete: cards may be behind it. Links are not followed: the run stops
  Time          `updated_at` in the card is the event time; the time of the scan orders the versions. If it is written more than
                once, none of the times is used: the card waits in `stuck`, and a deletion carries the last time that was read
  Cost          one listing and every card in full on every run, changed or not; only cards with other content are sent
  Upstream      Example Contacts export 3 (invented)

Bookmark  {"cards": {"root": 123, "scan_ms": 1796810400000, "cards": {"c-1": ["5e0c…", t_event_ms]},
                     "stuck": {}, "lost": {…}, "down": {…}}}
  `cards` lists what the ledger holds as present, each with a fingerprint of its file. The key is the device token, of which
  the server keeps only a hash, so nobody can use the bookmark to test guesses about an erased card. With a new token, every
  card is sent once more, and nothing is stored twice.
  `stuck` names every card that could not be read, also one whose size and time are the same: it may have been edited first.
  `root` is the folder's inode: an unmounted disk leaves an empty folder behind, and that is another folder, not an empty
  address book.
"""

from __future__ import annotations

import hmac
import json
import os
import stat
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

SOURCE, KIND, STREAM = "mac:example-contacts", "contact", "cards"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
TWICE = "updated_at is written more than once"
HIDDEN = "an entry is a link, or not the file or folder it was listed as: cards may be hidden behind it"


def scan(folder: str) -> dict[str, Path]:
    """Card id → file, from a complete listing. From any other one cards would look deleted, so it raises: OSError if a part cannot
    be read, ValueError with the reason if a part cannot be used. os.walk alone does not tell. It skips a folder it cannot read
    unless `onerror` raises, takes an entry whose type it cannot read for a file, and does not enter a link to a folder."""
    def fail(e: OSError) -> None:
        raise e
    found: dict[str, Path] = {}
    for root, folders, names in os.walk(folder, onerror=fail):
        for path in (Path(root, name) for name in names if name.endswith(".json")):
            card_id = path.relative_to(folder).as_posix().removesuffix(".json")
            if why := id_fault(card_id):                    # one card is unknown, so a missing one may be this one
                raise ValueError(why)
            found[card_id] = path
        for listed_as, entries in ((stat.S_ISDIR, folders), (stat.S_ISREG, names)):
            if not all(listed_as(os.lstat(os.path.join(root, name)).st_mode) for name in entries):
                raise ValueError(HIDDEN)
    return found


def fingerprint(card_id: str, raw: bytes, key: bytes) -> str:
    """The id is part of it, so an erased card does not show that it was equal to one that can still be read."""
    return hmac.new(key, os.fsencode(card_id) + b"\0" + raw, "sha256").hexdigest()


def id_fault(card_id: str) -> str | None:
    """Why this path cannot name a card, without quoting it. `storable` would give a name with a broken byte the id of another
    card, whose name has a real \ufffd there, and the server makes up an id for a record that has none."""
    if not card_id:
        return "a file is named only .json, so its card has no identity"
    return "the path of a file is not storable text, so its card has no identity" if storable(card_id) != card_id else None


def fields(raw: bytes) -> dict:
    """The card as it is written. Of a field written twice Python keeps the last value, but no time is more right than another.
    Here `updated_at` holds all its values, as a tuple, which JSON itself never gives."""
    written: list[tuple[str, object]] = []

    def keep(pairs: list[tuple[str, object]]) -> dict:
        written[:] = pairs                                  # the card itself is complete after every object in it
        return dict(pairs)
    card = json.loads(raw, object_pairs_hook=keep)
    times = tuple(x for name, x in written if name == "updated_at")
    return card | {"updated_at": times} if len(times) > 1 else card


def record(card_id: str, raw: bytes, scan_ms: int) -> dict:
    if why := id_fault(card_id):
        raise ValueError(why)
    card = fields(raw)
    if isinstance(card["updated_at"], tuple):
        raise ValueError(TWICE)
    at = datetime.fromisoformat(card["updated_at"])
    return {"source": SOURCE, "kind": KIND, "ext_id": card_id, "t_event_ms": (at - EPOCH) // timedelta(milliseconds=1),
            "tz_offset_min": at.utcoffset() // timedelta(minutes=1), "t_captured_ms": scan_ms,
            "payload": storable({"name": card["name"], "phone": card["phone"]})}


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
    saved = saved_bookmark(client.exchange([SOURCE]), SOURCE)       # raises if the source is withheld: that is not a first run
    state = saved.get(STREAM, {})
    try:
        root, found, after = os.stat(folder).st_ino, scan(folder), os.stat(folder).st_ino
    except OSError as e:                                    # missing, locked, no permission: unreadable, not empty
        stop(client, state, f"cannot list the folder: {type(e).__name__}", today)
    except ValueError as e:
        stop(client, state, str(e), today)
    if root != after or state.get("root", root) != root and not replaced:
        stop(client, state, "this is not the folder read before: a disk is not mounted, or the folder was replaced", today)
    known = state.get("stuck", {})
    cards = {i: entry for i, entry in state.get("cards", {}).items() if i}      # "" from an older bookmark: no deletion can reach it
    scan_ms = max(now_ms, state.get("scan_ms", 0) + 1)      # a clock set back must not put this scan before the last one
    state = {k: v for k, v in state.items() if k != "down"} | {"root": root, "scan_ms": scan_ms, "cards": cards,
                                                                "stuck": {i: why for i, why in known.items() if i in found or i in cards}}

    changes: list[tuple[dict, list | None]] = []
    key = client.headers["Authorization"].encode()
    for card_id, path in sorted(found.items()):
        try:
            raw = path.read_bytes()                         # compared and sent: a later write is seen by the next scan
            mark = fingerprint(card_id, raw, key)
            if cards.get(card_id, [None])[0] == mark:       # read, and the ledger has this one
                state["stuck"].pop(card_id, None)
                continue
            rec = record(card_id, raw, scan_ms)
        except (OSError, ValueError, KeyError, TypeError) as e:       # listed, so it exists: this one is unreadable, not gone
            why = TWICE if e.args == (TWICE,) else type(e).__name__         # another message could quote the card
            state["stuck"][card_id] = known.get(card_id, f"{why} (since {today})")
        else:
            changes.append((rec, [mark, rec["t_event_ms"]]))
    for card_id in sorted(cards.keys() - found.keys()):
        changes.append(({"source": SOURCE, "kind": KIND, "ext_id": card_id, "t_event_ms": cards[card_id][-1],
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
