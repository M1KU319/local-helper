"""Offline demonstration for #41: one Chrome profile and one Apple Notes account, delivered under docs/collector-contract.md.

Not a production collector. It runs on synthetic files, imports nothing from Chronicle, and leaves library generations and
device keys to #27 and permissions to #32. Pinned upstream, losses and costs: docs/chronicle-adapter.md.
The copy of a database, the delivery of a batch, and how a note is read and compared are production code in collectors/ (#52). Only here:
everything about Chrome (#49), the bytes of Notes attachments (#53), and a bookmark that is not conditional.

Chrome declaration
  Reads         `visits`, `urls` and `visit_source` of the one `History` file that is named. Not Preferences, Local State, Cookies
  Permission    read access to that file
  Backfill      every row the browser still holds, about 90 days
  Identity      `<db_generation>:<visit id>`. The caller names the generation. Another one, or ids that started again, pause the stream
  Modification  not followed. The browser can write `visit_duration` or the origin after the visit; an accepted row is not read again.
                `urls.title` is the current title of the address, not the title at that visit
  Deletion      the browser purges old rows; nothing is sent for them. A row that came and went between two runs is at most a gap in
                the ids, and it is counted only when a row with a higher id is read, if ever
  Time          `visit_time`: UTC microseconds since 1601, kept raw. No time zone is known
  Cost          one copy of the file per run, one indexed query for the rows after the bookmark
  Upstream      Chromium History. Compared with Chronicle 6caefe2

Apple Notes declaration
  Reads         the notes, attachments and folders of the one account that is named, and files below `Accounts/<account_id>`. Of other
                notes, only the id and the links to account and folder, and none of it leaves this machine. Not Contacts, not the iCloud account files.
                Folder and media rows have no account of their own in the synthetic schema: their names are what a selected note or
                attachment refers to, not checked against the account. A note whose folder cannot be told waits (collectors/apple_notes.py).
                Bytes are held to it separately: no file outside that folder is opened
  Permission    read access to the folder of `NoteStore.sqlite`
  Backfill      the notes that exist now. The text of deleted fragments is not in the store
  Identity      `ZIDENTIFIER` in the named account. Renamed folders and accounts change no identity
  Modification  a note with other content is a new version; the content itself is compared, attachment bytes included
  Deletion      a note that no row of a complete listing mentions. A row that cannot be placed is not a deletion
  Time          seconds since 2001, UTC, kept raw. The time of the scan orders the versions
  Cost          one copy of the database and every note and local attachment of the account on every run
  Upstream      Apple Notes Core Data store. Compared with Chronicle 6caefe2

Bookmarks
  {"visits": {"generation", "profile_id", "id", "accepted_id", "visit_time_chrome_us", "stuck", "lost", "down"}}
  {"notes": {"account_id", "scan_ms", "notes": {id: [fingerprint, t_event_ms, [parts the ledger has]]}, "stuck", "lost", "down"}}
  `id` is how far the rows were looked at. `visit_time_chrome_us` is the time of `accepted_id`, the last visit the ledger took: only that shows
  that the library is still the same one. A refused row shows nothing, because it can still be corrected.
  `lost.unproven` says how many of `lost.n` are only visit ids without a row: purged before they were read, or never used.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, NoReturn

from collectors.apple_notes import KIND as NOTES_KIND
from collectors.apple_notes import STREAM as NOTES_STREAM
from collectors.apple_notes import described, flag, judge, read_notes
from collectors.delivery import INT, PAGE, TEXT, Item, Save, Unknown, deliver, lose, typed, unchanged
from collectors.sqlite_snapshot import UNREADABLE, IdentityAmbiguityError, columns, snapshot
from evaluation.chronicle.harness import CHROME_EPOCH_OFFSET_MS
from local_helper.client import Client, UploadError, saved_bookmark

CHROME_KIND, CHROME_STREAM = "browser.visit", "visits"
ORIGINS = {0: "synced", 1: "local", 2: "extension", 3: "imported_firefox", 4: "imported_ie", 5: "imported_safari", 6: "imported_other"}
DRAWINGS = ("com.apple.paper", "com.apple.drawing", "com.apple.drawing.2")
NOT_FILES = ("com.apple.notes.table",)          # the only type without a file in the #40 evidence. Another one without a reference is unknown
MIME = {"public.jpeg": "image/jpeg", "public.png": "image/png", "com.adobe.pdf": "application/pdf"}


# ───────────── both sources ─────────────

def _named(source: str, **names: str) -> None:
    """The caller names every identity. Nothing is taken from a display name, and no name can also be a path."""
    if source in ("secretary", "mac:gateway", "local-helper") or not re.fullmatch(r"[A-Za-z0-9_.:@+\-/]{1,200}", source):
        raise IdentityAmbiguityError("the source name is reserved or not valid")
    for what, name in names.items():
        if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._\- ]{0,118}[A-Za-z0-9])?", name):
            raise IdentityAmbiguityError(f"{what} is missing or not a plain name")


def _stop(client: Client, source: str, saved: dict, stream: str, why: str, today: str) -> NoReturn:
    """The stream stands still: say so in the bookmark, keep the position, end with an error."""
    state = saved.get(stream, {})
    client.upload([], cursors={source: {**saved, stream: {**state, "down": {"day": today, **state.get("down", {}), "why": why}}}})
    raise SystemExit(f"{stream}: {why}")


def _saving(client: Client, source: str, saved: dict, stream: str) -> Save:
    def save(records: list[dict], state: dict, files: dict) -> dict:
        """`Client.upload` asks which files are missing and names their source. A file that was removed after that answer, or bytes that
        changed on the way, are worth one more try from the start."""
        batch: tuple[Any, ...] = (records, files, {source: {**saved, stream: state}})
        try:
            return client.upload(*batch)
        except UploadError as e:
            if not isinstance(e.body, dict) or e.body.get("error") not in ("missing_blobs", "hash_mismatch"):
                raise
        return client.upload(*batch)
    return save


# ───────────── Chrome ─────────────

def _read_visits(path: Path, state: dict) -> tuple[int, list[dict], list[str]]:
    """The highest id ever issued, the rows in `stuck` and after the bookmark, and the optional columns this library does not have."""
    with snapshot(path) as db:
        columns(db, "urls", "id", "url", "title")
        have = columns(db, "visits", "id", "url", "visit_time", "from_visit", "transition")
        gaps = [c for c in ("opener_visit", "visit_duration") if c not in have]
        origin = {"id", "source"} <= columns(db, "visit_source")
        if not origin:
            gaps.append("visit_source")
        if db.execute("SELECT 1 FROM visits WHERE typeof(id) != 'integer' OR id < 1").fetchone():
            raise IdentityAmbiguityError("a visit has no usable id")
        issued = db.execute("SELECT max(id) FROM visits").fetchone()[0] or 0
        if columns(db, "sqlite_sequence"):
            issued = max(issued, db.execute("SELECT max(seq) FROM sqlite_sequence WHERE name = 'visits'").fetchone()[0] or 0)
        at, then = state.get("id"), state.get("visit_time_chrome_us")
        if at is not None:
            here = db.execute("SELECT visit_time FROM visits WHERE id = ?", (state["accepted_id"],)).fetchone()
            if issued < at or then is not None and here is not None and here[0] != then:
                raise IdentityAmbiguityError("visit ids started again, so this may be another library: paused until its identity is decided (#27)")
        optional = [f"v.{c}" if c not in gaps else f"NULL AS {c}" for c in ("opener_visit", "visit_duration")]
        rows = [dict(r) for r in db.execute(
            f"SELECT v.id, v.url AS url_id, u.id AS known_url_id, u.url, u.title, v.visit_time, v.from_visit, v.transition, {', '.join(optional)},"
            f" {'s.id AS origin_id, s.source AS visit_source' if origin else 'NULL AS origin_id, NULL AS visit_source'}"
            f" FROM visits v LEFT JOIN urls u ON u.id = v.url {'LEFT JOIN visit_source s ON s.id = v.id' if origin else ''}"
            " WHERE v.id > ? OR v.id IN (SELECT value FROM json_each(?)) ORDER BY v.id",
            (at or 0, json.dumps([int(i) for i in state["stuck"]])))]
        if len({r["id"] for r in rows}) != len(rows):
            raise IdentityAmbiguityError("a visit is listed twice")
        return issued, rows, gaps


def _visit(row: dict, gaps: list[str], source: str, profile_id: str, generation: str) -> dict:
    """The record. Raises Unknown when no honest record is possible."""
    typed(row, (int,), "url_id", "visit_time", "transition")
    typed(row, INT, "from_visit", "opener_visit", "visit_duration", "visit_source")
    typed(row, TEXT, "title")
    typed(row, TEXT if row["known_url_id"] is None else (str,), "url")
    if "visit_source" in gaps or row["origin_id"] is not None and row["visit_source"] not in ORIGINS:
        origin = "unknown"
    else:                           # Chromium writes no `visit_source` row for a page opened on this machine
        origin = "local" if row["origin_id"] is None else ORIGINS[row["visit_source"]]
    t = row["visit_time"] // 1000 - CHROME_EPOCH_OFFSET_MS
    return unchanged({"source": source, "kind": CHROME_KIND, "ext_id": f"{generation}:{row['id']}", "t_event_ms": t, "t_captured_ms": t, "payload": {
        "profile_id": profile_id, "db_generation": generation, "visit_id": row["id"], "url_id": row["url_id"], "url": row["url"],
        "url_row_missing": row["known_url_id"] is None, "title": row["title"], "title_scope": "url_current_mutable",
        "visit_time_chrome_us": row["visit_time"], "sub_ms_us": row["visit_time"] % 1000, "visit_duration_us": row["visit_duration"],
        "from_visit": row["from_visit"], "opener_visit": row["opener_visit"], "transition": row["transition"],
        "visit_source": row["visit_source"], "visit_source_label": origin, "schema_gaps": gaps}})


def sync_chrome(client: Client, history_path: str | Path, *, source: str, profile_id: str, db_generation: str, today: str, page_size: int = PAGE) -> dict:
    """`profile_id` is the profile's folder name, which stays when the profile is renamed. `db_generation` names the library."""
    _named(source, profile_id=profile_id, db_generation=db_generation)
    saved = saved_bookmark(client.exchange([source]), source)           # raises if the source is withheld: that is not a first run
    state = {"stuck": {}, **saved.get(CHROME_STREAM, {})}
    state.setdefault("accepted_id", state.get("id"))        # an older bookmark has the time of its last row, accepted or not: a mismatch still pauses
    for what, name in (("generation", db_generation), ("profile_id", profile_id)):
        if state.get(what, name) != name:
            _stop(client, source, saved, CHROME_STREAM, f"{what} mismatch with the bookmark: paused until the identity is decided (#27)", today)
    try:
        issued, rows, gaps = _read_visits(Path(history_path), state)
    except UNREADABLE as e:         # unreadable, not empty
        _stop(client, source, saved, CHROME_STREAM, f"cannot read the History file: {type(e).__name__}: {getattr(e, 'strerror', None) or e}", today)

    resumed, listed = "id" in state, {r["id"] for r in rows}
    if not resumed:                 # rows that were purged before the first run were never within reach
        state |= {"id": rows[0]["id"] - 1 if rows else issued, "accepted_id": 0, "visit_time_chrome_us": None}
    state = {k: v for k, v in state.items() if k != "down"} | {"generation": db_generation, "profile_id": profile_id}
    for key in sorted(state["stuck"].keys() - {str(i) for i in listed}, key=int):            # was seen, never accepted, and is purged now
        state = lose(state, 1, int(key), state["stuck"][key], today)
        state["stuck"] = {k: v for k, v in state["stuck"].items() if k != key}

    def settle(state: dict, items: list[Item], sent: list[Item]) -> dict:
        """The position moves over these items and over the ids between them that have no row. After the first run those are counted.
        The proof of the library moves only to what is accepted with this bookmark."""
        if sent and int(sent[-1].key) >= state["accepted_id"]:
            state = {**state, "accepted_id": int(sent[-1].key), "visit_time_chrome_us": sent[-1].record["payload"]["visit_time_chrome_us"]}
        new = [int(i.key) for i in items if int(i.key) > state["id"]]
        if not new:
            return state
        absent = new[-1] - state["id"] - len(new)
        if resumed and absent:
            last = next(n for n in range(new[-1], state["id"], -1) if n not in listed)
            state = lose(state, absent, last, "ids without a row: purged before they were read, or never used; an upper bound", today, unproven=absent)
        return {**state, "id": new[-1]}

    items = []
    for row in rows:
        try:
            items.append(Item(str(row["id"]), _visit(row, gaps, source, profile_id, db_generation)))
        except Unknown as e:
            items.append(Item(str(row["id"]), None, str(e)))
    return deliver(_saving(client, source, saved, CHROME_STREAM), state, items, settle, today, page_size)


# ───────────── Apple Notes ─────────────

def _read_inside(base: Path, *parts: str) -> bytes | None:
    """The file below `base`, None when there is none. Each part is one plain name and no step may be a link, so what a row says cannot
    lead out of the folder of the account."""
    if any(p in (".", "..") or "/" in p or "\0" in p for p in parts):
        raise Unknown("attachment: unsafe path")
    at = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for n, part in enumerate(parts, 1):
            step = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | (os.O_NONBLOCK if n == len(parts) else os.O_DIRECTORY), dir_fd=at)
            os.close(at)
            at = step
        if not stat.S_ISREG(os.fstat(at).st_mode):
            raise Unknown("attachment: not a regular file")
        with os.fdopen(os.dup(at), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:            # a link (ELOOP, ENOTDIR), no permission, a read error
        raise Unknown(f"attachment: {errno.errorcode.get(e.errno, 'OSError')}") from None
    finally:
        os.close(at)


def _attachment(base: Path, account_id: str, row: dict) -> tuple[dict, dict | None, bytes]:
    """What the store says about an attachment, its state, and its file if there is one. Not the numbers of rows: another one is no change."""
    typed(row, TEXT, "uti", "title", "media_id", "generation", "filename", "fallback_image_gen", "fallback_pdf_gen")
    typed(row, INT, "media_pk")
    uti, rendered, mime = row["uti"] or "", True, None
    if uti in DRAWINGS:
        parts, mime = ("FallbackImages", row["id"], row["fallback_image_gen"], "FallbackImage.png"), "image/png"
    elif uti.startswith("com.apple.paper.doc"):
        parts, mime = ("FallbackPDFs", row["id"], row["fallback_pdf_gen"], "FallbackPDF.pdf"), "application/pdf"
    else:
        parts, rendered, mime = ("Media", row["media_id"], row["generation"], row["filename"]), False, MIME.get(uti)
    told = {k: v for k, v in row.items() if k not in ("note_pk", "media_pk")} | {
        "marked_for_deletion": flag(row, "marked_for_deletion"), "expected_relative_path": None, "sha256": None, "byte_size": None}
    if uti not in NOT_FILES and all(parts):
        told["expected_relative_path"] = "/".join(("Accounts", account_id, *parts))
    if told["marked_for_deletion"]:
        return told | {"state": "marked_for_deletion"}, None, b""
    if uti in NOT_FILES:
        return told | {"state": "non_file_inline_object"}, None, b""
    if not all(parts):
        return told | {"state": "reference_missing"}, None, b""
    raw = _read_inside(base, "Accounts", account_id, *parts)
    if raw is None:                 # the store names a file that is not here. Whether iCloud has it is not known
        return told | {"state": "local_file_missing"}, None, b""
    sha = hashlib.sha256(raw).hexdigest()
    return (told | {"state": "rendered_fallback_archived" if rendered else "local_bytes_archived", "sha256": sha, "byte_size": len(raw)},
            {"sha256": sha, "role": "rendered_fallback" if rendered else "original", "mime": mime, "name": parts[-1]}, raw)


def _note(row: dict, base: Path, source: str, account_id: str, scan_ms: int) -> tuple[dict, dict, dict[str, str]]:
    """The record, its files, and the parts that are unknown (part → state). Raises Unknown when no honest record is possible."""
    t_event_ms, payload, unknown = described(row)
    read = [_attachment(base, account_id, a) for a in row["attachments"]]
    unknown |= {f"attachment {told['id']}": told["state"] for told, _, _ in read if told["state"] in ("reference_missing", "local_file_missing")}
    record = unchanged({
        "source": source, "kind": NOTES_KIND, "ext_id": row["id"], "t_event_ms": t_event_ms, "t_captured_ms": scan_ms,
        "payload": {"account_id": account_id, **payload, "attachments": [told for told, _, _ in read]}, "blobs": [blob for _, blob, _ in read if blob]})
    return record, {blob["sha256"]: (raw, blob["mime"]) for _, blob, raw in read if blob}, unknown


def sync_apple_notes(client: Client, note_store_path: str | Path, *, source: str, account_id: str, now_ms: int, today: str, page_size: int = PAGE) -> dict:
    _named(source, account_id=account_id)
    path = Path(note_store_path)
    saved = saved_bookmark(client.exchange([source]), source)           # raises if the source is withheld: that is not a first run
    state = {"stuck": {}, "notes": {}, **saved.get(NOTES_STREAM, {})}
    known, stuck = state["notes"], dict(state["stuck"])
    if state.get("account_id", account_id) != account_id:
        _stop(client, source, saved, NOTES_STREAM, "account_id mismatch with the bookmark: paused until the identity is decided (#27)", today)
    try:
        with snapshot(path) as db:
            notes, unplaced, mentioned = read_notes(db, account_id, known, stuck)
    except UNREADABLE as e:         # unreadable, not empty
        _stop(client, source, saved, NOTES_STREAM, f"cannot read the note store: {type(e).__name__}: {getattr(e, 'strerror', None) or e}", today)
    scan_ms = max(now_ms, state.get("scan_ms", 0) + 1)      # a clock set back must not put this scan before the last one

    items = [Item(i, None, why) for i, why in sorted(unplaced.items())]
    token = client.headers["Authorization"].encode()
    for row in notes:
        note_id = row["id"]
        try:
            record, files, unknown = _note(row, path.parent, source, account_id, scan_ms)
        except Unknown as e:
            items.append(Item(note_id, None, str(e)))
            continue
        parts = {f"attachment {a['id']}" for a in record["payload"]["attachments"] if a["sha256"]} | {"body"} - unknown.keys()
        absent = {part: how for part, how in unknown.items() if how == "local_file_missing"}       # not named in `stuck`, unless the ledger has the bytes
        item = judge(note_id, record, parts, {part: how for part, how in unknown.items() if part not in absent}, row["adrift"] | absent, known.get(note_id), token, files)
        if item:
            items.append(item)
        else:
            stuck.pop(note_id, None)                        # read, and the ledger has this one
    for note_id in sorted(known.keys() - mentioned):
        items.append(Item(note_id, {"source": source, "kind": NOTES_KIND, "ext_id": note_id, "t_event_ms": known[note_id][1], "t_captured_ms": scan_ms,
                                    "gone": True, "payload": {}}))
    state = {k: v for k, v in state.items() if k != "down"} | {"account_id": account_id, "scan_ms": scan_ms}
    for note_id in sorted(stuck.keys() - mentioned - known.keys()):     # never delivered, and now it is gone
        state = lose(state, 1, note_id, stuck[note_id], today)
    tried = {i.key for i in items}
    state["stuck"] = {k: v for k, v in stuck.items() if k in tried}

    def settle(state: dict, _items: list[Item], sent: list[Item]) -> dict:
        now = state["notes"] | {i.key: i.entry for i in sent}
        return {**state, "notes": {k: entry for k, entry in now.items() if entry}}

    return deliver(_saving(client, source, saved, NOTES_STREAM), state, items, settle, today, page_size)
