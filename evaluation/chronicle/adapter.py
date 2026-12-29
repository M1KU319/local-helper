"""Offline demonstration for #41: one Chrome profile and one Apple Notes account, delivered under docs/collector-contract.md.

Not a production collector. It runs on synthetic files, imports nothing from Chronicle, and leaves library generations and
device keys to #27 and permissions to #32. Pinned upstream, losses and costs: docs/chronicle-adapter.md.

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
                notes, only the id and the account link, and neither leaves this machine. Not Contacts, not the iCloud account files.
                Folder and media rows have no account of their own in the synthetic schema: their names are what a selected note or
                attachment refers to, not checked against the account. Bytes are held to it separately: no file outside that folder is opened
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
import hmac
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from evaluation.chronicle.harness import CHROME_EPOCH_OFFSET_MS
from evaluation.chronicle.notes_fidelity import APPLE_EPOCH_OFFSET_SECONDS, decode_raw_note_zdata_independently
from local_helper.client import MAX_PAYLOAD_BYTES, Client, UploadError, payload_bytes, saved_bookmark, storable

CHROME_KIND, CHROME_STREAM = "browser.visit", "visits"
NOTES_KIND, NOTES_STREAM = "apple_notes.note", "notes"
PAGE = 100          # 100 payloads of at most 512 KiB fit in one 64 MiB batch

ORIGINS = {0: "synced", 1: "local", 2: "extension", 3: "imported_firefox", 4: "imported_ie", 5: "imported_safari", 6: "imported_other"}
DRAWINGS = ("com.apple.paper", "com.apple.drawing", "com.apple.drawing.2")
NOT_FILES = ("com.apple.notes.table",)          # the only type without a file in the #40 evidence. Another one without a reference is unknown
MIME = {"public.jpeg": "image/jpeg", "public.png": "image/png", "com.adobe.pdf": "application/pdf"}
OBJECTS = "ZICCLOUDSYNCINGOBJECT"
INT, NUMBER, TEXT, BLOB = (int, type(None)), (int, float, type(None)), (str, type(None)), (bytes, type(None))
YEARS = (-62_104_060_800, 253_370_764_800)      # 0002-01-01 to 9999-01-01 in Unix seconds: the times a record can have

log = logging.getLogger(__name__)


class SchemaDriftError(ValueError):
    """The database does not have the tables or columns this adapter was written for."""


class IdentityAmbiguityError(ValueError):
    """It is not certain which profile, account, library or item this is."""


class Unknown(ValueError):
    """One item could not be established. The message goes into the bookmark: it names fields, never content."""


class Item(NamedTuple):
    key: str
    record: dict | None             # None: nothing can be sent
    why: str | None = None          # goes into `stuck`, also beside a record that says itself what is unknown
    files: dict[str, tuple[bytes, str | None]] = {}
    entry: list | None = None       # Notes: what the bookmark keeps about the delivered note, None when it is gone


# ───────────── both sources ─────────────

def _named(source: str, **names: str) -> None:
    """The caller names every identity. Nothing is taken from a display name, and no name can also be a path."""
    if source in ("secretary", "mac:gateway", "local-helper") or not re.fullmatch(r"[A-Za-z0-9_.:@+\-/]{1,200}", source):
        raise IdentityAmbiguityError("the source name is reserved or not valid")
    for what, name in names.items():
        if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._\- ]{0,118}[A-Za-z0-9])?", name):
            raise IdentityAmbiguityError(f"{what} is missing or not a plain name")


@contextmanager
def _snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    """A private copy of the database with its -wal or -journal: readable under an exclusive lock, and nothing is written beside the original."""
    path.open("rb").close()         # missing, a folder, not permitted
    files = [path, Path(f"{path}-wal"), Path(f"{path}-journal")]

    def stamps() -> list:
        return [(s.st_ino, s.st_size, s.st_mtime_ns) for f in files if f.exists() for s in [f.stat()]]

    with tempfile.TemporaryDirectory(prefix="lh-chronicle-") as tmp:
        for _ in range(3):
            before = stamps()
            for f in files:
                (Path(tmp) / f.name).unlink(missing_ok=True)
                if f.exists():
                    shutil.copyfile(f, Path(tmp) / f.name)
            if before == stamps():
                break
        else:
            raise OSError("the database changed while it was copied")
        db = sqlite3.connect(Path(tmp) / path.name)
        try:
            # TEXT is always str and only a BLOB is bytes. Bytes that are not UTF-8 become lone surrogates: distinct, and refused by `_unchanged`
            db.row_factory, db.text_factory = sqlite3.Row, lambda raw: raw.decode("utf-8", "surrogateescape")
            yield db
        finally:
            db.close()


def _columns(db: sqlite3.Connection, table: str, *needed: str) -> set[str]:
    have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
    if missing := sorted(set(needed) - have):
        raise SchemaDriftError(f"{table} has no {', '.join(missing)}")
    return have


def _typed(row: dict, kinds: tuple, *names: str) -> None:
    """A value of another type is unknown: not converted, not dropped."""
    for name in names:
        if not isinstance(row[name], kinds) or isinstance(row[name], float) and not math.isfinite(row[name]):
            raise Unknown(f"{name}: unexpected {type(row[name]).__name__}")


def _unchanged(record: dict) -> dict:
    """The record, if the ledger can keep all of it as it is. `storable` shows what it cannot keep (NUL, text that is not UTF-8). Nothing is
    cleaned here: the rest would be another text, and it would count as delivered."""
    if storable(record) != record:
        raise Unknown(f"{', '.join(k for k, v in record['payload'].items() if storable(v) != v)}: text that cannot be stored unchanged")
    return record


def _lose(state: dict, n: int, last: int | str, why: str, today: str, unproven: int = 0) -> dict:
    was = state.get("lost", {})
    return {**state, "lost": {"n": was.get("n", 0) + n, "last": last, "why": why, "day": today, "unproven": was.get("unproven", 0) + unproven}}


def _stop(client: Client, source: str, saved: dict, stream: str, why: str, today: str) -> NoReturn:
    """The stream stands still: say so in the bookmark, keep the position, end with an error."""
    state = saved.get(stream, {})
    client.upload([], cursors={source: {**saved, stream: {**state, "down": {"day": today, **state.get("down", {}), "why": why}}}})
    raise SystemExit(f"{stream}: {why}")


def _upload(client: Client, *batch: Any) -> dict:
    """`Client.upload` asks which files are missing and names their source. A file that was removed after that answer, or bytes that
    changed on the way, are worth one more try from the start."""
    try:
        return client.upload(*batch)
    except UploadError as e:
        if not isinstance(e.body, dict) or e.body.get("error") not in ("missing_blobs", "hash_mismatch"):
            raise
    return client.upload(*batch)


def _deliver(client: Client, source: str, saved: dict, stream: str, state: dict, items: list[Item],
             settle: Callable[[dict, list[Item], list[Item]], dict], today: str) -> tuple[dict, dict]:
    """One batch: records and the bookmark that covers exactly these items take effect together. Refused items go to `stuck` and the
    others are sent again. A batch that is too large is halved; one record that is still too large has a file that is."""
    why = {i.key: i.why for i in items if i.why}
    refused = {i.key: "payload over 512 KiB" for i in items if i.record and payload_bytes(i.record["payload"]) > MAX_PAYLOAD_BYTES}
    while True:
        why |= refused
        sent = [i for i in items if i.record and i.key not in refused]
        stuck = {k: v for k, v in state["stuck"].items() if k in why or k not in {i.key for i in sent}}
        stuck |= {k: stuck.get(k, f"{v} (since {today})") for k, v in why.items()}
        now = {**settle(state, items, sent), "stuck": stuck}
        try:
            receipt = _upload(client, [i.record for i in sent], {sha: f for i in sent for sha, f in i.files.items()}, {source: {**saved, stream: now}})
            return now, {k: receipt[k] for k in ("new", "same", "refused")}
        except UploadError as e:
            bad = e.body.get("bad") if e.status == 422 and isinstance(e.body, dict) else None
            if e.status == 413 and len(sent) > 1:
                half = len(items) // 2
                state, first = _deliver(client, source, saved, stream, state, items[:half], settle, today)
                state, second = _deliver(client, source, saved, stream, state, items[half:], settle, today)
                return state, {k: first[k] + second[k] for k in first}
            if e.status == 413 and sent and sent[0].files:
                refused[sent[0].key] = "a file is over the size limit"
            elif bad and bad[0]["line"] > 1:            # line 1 is the batch header
                refused |= {sent[b["line"] - 2].key: b["error"] for b in bad}
            else:                                       # not about single records: nothing was stored, the bookmark did not move
                raise


def _run(client: Client, source: str, saved: dict, stream: str, state: dict, items: list[Item],
         settle: Callable[[dict, list[Item], list[Item]], dict], today: str, page: int) -> dict:
    total = {"new": 0, "same": 0, "refused": 0}
    for n in range(0, len(items) or 1, page):           # nothing to send is still one batch: the bookmark, no records
        state, receipt = _deliver(client, source, saved, stream, state, items[n:n + page], settle, today)
        total = {k: total[k] + receipt[k] for k in total}
    return {**total, "stuck": len(state["stuck"]), "lost": state.get("lost", {}).get("n", 0)}


# ───────────── Chrome ─────────────

def _read_visits(path: Path, state: dict) -> tuple[int, list[dict], list[str]]:
    """The highest id ever issued, the rows in `stuck` and after the bookmark, and the optional columns this library does not have."""
    with _snapshot(path) as db:
        _columns(db, "urls", "id", "url", "title")
        have = _columns(db, "visits", "id", "url", "visit_time", "from_visit", "transition")
        gaps = [c for c in ("opener_visit", "visit_duration") if c not in have]
        origin = {"id", "source"} <= _columns(db, "visit_source")
        if not origin:
            gaps.append("visit_source")
        if db.execute("SELECT 1 FROM visits WHERE typeof(id) != 'integer' OR id < 1").fetchone():
            raise IdentityAmbiguityError("a visit has no usable id")
        issued = db.execute("SELECT max(id) FROM visits").fetchone()[0] or 0
        if _columns(db, "sqlite_sequence"):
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
    _typed(row, (int,), "url_id", "visit_time", "transition")
    _typed(row, INT, "from_visit", "opener_visit", "visit_duration", "visit_source")
    _typed(row, TEXT, "title")
    _typed(row, TEXT if row["known_url_id"] is None else (str,), "url")
    if "visit_source" in gaps or row["origin_id"] is not None and row["visit_source"] not in ORIGINS:
        origin = "unknown"
    else:                           # Chromium writes no `visit_source` row for a page opened on this machine
        origin = "local" if row["origin_id"] is None else ORIGINS[row["visit_source"]]
    t = row["visit_time"] // 1000 - CHROME_EPOCH_OFFSET_MS
    return _unchanged({"source": source, "kind": CHROME_KIND, "ext_id": f"{generation}:{row['id']}", "t_event_ms": t, "t_captured_ms": t, "payload": {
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
    except (OSError, sqlite3.Error, SchemaDriftError, IdentityAmbiguityError) as e:         # unreadable, not empty
        _stop(client, source, saved, CHROME_STREAM, f"cannot read the History file: {type(e).__name__}: {getattr(e, 'strerror', None) or e}", today)

    resumed, listed = "id" in state, {r["id"] for r in rows}
    if not resumed:                 # rows that were purged before the first run were never within reach
        state |= {"id": rows[0]["id"] - 1 if rows else issued, "accepted_id": 0, "visit_time_chrome_us": None}
    state = {k: v for k, v in state.items() if k != "down"} | {"generation": db_generation, "profile_id": profile_id}
    for key in sorted(state["stuck"].keys() - {str(i) for i in listed}, key=int):            # was seen, never accepted, and is purged now
        state = _lose(state, 1, int(key), state["stuck"][key], today)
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
            state = _lose(state, absent, last, "ids without a row: purged before they were read, or never used; an upper bound", today, unproven=absent)
        return {**state, "id": new[-1]}

    items = []
    for row in rows:
        try:
            items.append(Item(str(row["id"]), _visit(row, gaps, source, profile_id, db_generation)))
        except Unknown as e:
            items.append(Item(str(row["id"]), None, str(e)))
    return _run(client, source, saved, CHROME_STREAM, state, items, settle, today, page_size)


# ───────────── Apple Notes ─────────────

def _usable(item_id: Any) -> bool:
    return isinstance(item_id, str) and bool(item_id.strip()) and storable(item_id) == item_id and len(item_id) <= 500


def _flag(row: dict, name: str) -> bool:
    """Unset is no, and only 1 is yes. Any other value does not say that something was deleted or locked."""
    if row[name] not in (None, 0, 1):
        raise Unknown(f"{name}: not 0, 1 or unset")
    return bool(row[name])


def _read_notes(path: Path, account_id: str, known: dict[str, list], stuck: dict[str, str],
                ) -> tuple[list[dict], dict[int, list[dict]], dict[str, str], set[str], dict[str, str]]:
    """The notes of the account, their attachments, its notes that cannot be placed now (id → why), every note id that may still exist, and
    the delivered attachments that are still in the store but not surely with any note (part → why)."""
    seen = known.keys() | stuck.keys()          # a row said that these belong to the account when they were delivered or set aside
    with _snapshot(path) as db:
        _columns(db, "Z_PRIMARYKEY", "Z_ENT", "Z_NAME")
        _columns(db, "ZICNOTEDATA", "Z_PK", "ZNOTE", "ZDATA")
        _columns(db, OBJECTS, "Z_PK", "Z_ENT", "ZIDENTIFIER", "ZMARKEDFORDELETION", "ZTITLE1", "ZCREATIONDATE3", "ZMODIFICATIONDATE1", "ZISPASSWORDPROTECTED",
                 "ZISPINNED", "ZFOLDER", "ZACCOUNT7", "ZREPLICAIDTOUSERIDDICTDATA", "ZSERVERRECORDDATA", "ZSERVERSHAREDATA", "ZTITLE2", "ZFOLDERTYPE",
                 "ZZONEOWNERNAME", "ZNOTE", "ZTYPEUTI", "ZTITLE", "ZMEDIA", "ZACCOUNT1", "ZFILENAME", "ZGENERATION1", "ZFALLBACKIMAGEGENERATION",
                 "ZFALLBACKPDFGENERATION")
        entity = {r["Z_NAME"]: r["Z_ENT"] for r in db.execute("SELECT Z_NAME, Z_ENT FROM Z_PRIMARYKEY")}
        if missing := sorted({"ICNote", "ICAccount", "ICFolder", "ICAttachment", "ICMedia"} - entity.keys()):
            raise SchemaDriftError(f"Z_PRIMARYKEY has no {', '.join(missing)}")
        ask = {**entity, "account_id": account_id, "seen": json.dumps(sorted(seen)),
               "parts": json.dumps(sorted({part for entry in known.values() for part in entry[2]}))}
        accounts = db.execute(f"SELECT Z_PK FROM {OBJECTS} WHERE Z_ENT = :ICAccount AND ZIDENTIFIER = :account_id", ask).fetchall()
        if len(accounts) != 1:
            raise IdentityAmbiguityError(f"{len(accounts)} accounts have the declared account_id")
        ask["account"] = accounts[0]["Z_PK"]

        # Who owns what comes first. Content is read only for what belongs to the account, and only its ids can reach the bookmark.
        ours, unowned, elsewhere = [], [], []
        for r in db.execute(f"SELECT n.ZIDENTIFIER AS id, n.Z_ENT = :ICNote AS is_note, a.Z_PK AS account FROM {OBJECTS} n"
                            f" LEFT JOIN {OBJECTS} a ON a.Z_PK = n.ZACCOUNT7 AND a.Z_ENT = :ICAccount"
                            " WHERE n.Z_ENT = :ICNote OR n.ZIDENTIFIER IN (SELECT value FROM json_each(:seen))", ask):
            (unowned if not r["is_note"] or r["account"] is None else ours if r["account"] == ask["account"] else elsewhere).append(r["id"])
        if not all(_usable(i) for i in ours):
            raise IdentityAmbiguityError("a note has no usable ZIDENTIFIER, so the listing is not complete")
        if len(set(ours)) != len(ours):
            raise IdentityAmbiguityError("two notes have the same ZIDENTIFIER")
        its_own = seen | set(ours)
        unplaced = {i: "it is listed under another account" for i in elsewhere if i in seen and i not in ours}
        unplaced |= {i: "its ZIDENTIFIER is not unique" if i in ours else "it cannot be placed in an account" for i in unowned if i in its_own}
        mentioned = {i for i in ours + unowned + elsewhere if isinstance(i, str)}
        if not all(_usable(i) for i in unowned):        # such a row can be any note that is missing, so none of them is known to be gone
            unplaced |= {i: "it is not listed, but the listing may not be complete" for i in seen - mentioned}
        if strangers := sum(i not in its_own for i in unowned):         # nothing shows that they are the account's, so only this machine is told
            log.warning("%d notes without a known account were left out", strangers)

        mine = f"SELECT Z_PK FROM {OBJECTS} WHERE Z_ENT = :ICNote AND ZACCOUNT7 = :account"
        foreign = {r["ZNOTE"] for r in db.execute(
            f"SELECT ZNOTE FROM {OBJECTS} WHERE Z_ENT = :ICAttachment AND ZACCOUNT1 IS NOT :account AND ZNOTE IN ({mine})", ask)}
        notes: dict[int, dict] = {}
        for r in db.execute(
                "SELECT n.Z_PK AS pk, n.ZIDENTIFIER AS id, n.ZTITLE1 AS title, n.ZMARKEDFORDELETION AS marked_for_deletion, n.ZCREATIONDATE3 AS created_apple,"
                " n.ZMODIFICATIONDATE1 AS modified_apple, n.ZISPASSWORDPROTECTED AS locked, n.ZISPINNED AS pinned, f.ZIDENTIFIER AS folder_id,"
                " f.ZTITLE2 AS folder_title, f.ZFOLDERTYPE AS folder_type, f.ZZONEOWNERNAME AS folder_owner, d.ZDATA AS zdata,"
                " n.ZSERVERRECORDDATA IS NOT NULL AS has_server_record, n.ZSERVERSHAREDATA IS NOT NULL AS has_server_share,"
                f" n.ZREPLICAIDTOUSERIDDICTDATA IS NOT NULL AS has_replica_map FROM {OBJECTS} n LEFT JOIN ZICNOTEDATA d ON d.ZNOTE = n.Z_PK"
                f" LEFT JOIN {OBJECTS} f ON f.Z_PK = n.ZFOLDER AND f.Z_ENT = :ICFolder WHERE n.Z_PK IN ({mine}) ORDER BY n.Z_PK", ask):
            if r["pk"] in foreign:
                unplaced[r["id"]] = "an attachment does not belong to the account"
            elif r["pk"] in notes:
                unplaced[r["id"]] = "it has two bodies"
            notes[r["pk"]] = dict(r)
        attachments: dict[int, list[dict]] = {}
        for r in db.execute(
                "SELECT a.ZNOTE AS note_pk, a.ZIDENTIFIER AS id, a.ZTYPEUTI AS uti, a.ZTITLE AS title, a.ZMARKEDFORDELETION AS marked_for_deletion,"
                " a.ZMEDIA AS media_pk, m.ZIDENTIFIER AS media_id, m.ZGENERATION1 AS generation, m.ZFILENAME AS filename,"
                f" a.ZFALLBACKIMAGEGENERATION AS fallback_image_gen, a.ZFALLBACKPDFGENERATION AS fallback_pdf_gen FROM {OBJECTS} a"
                f" LEFT JOIN {OBJECTS} m ON m.Z_PK = a.ZMEDIA AND m.Z_ENT = :ICMedia"
                f" WHERE a.Z_ENT = :ICAttachment AND a.ZACCOUNT1 = :account AND a.ZNOTE IN ({mine}) ORDER BY a.Z_PK", ask):
            attachments.setdefault(r["note_pk"], []).append(dict(r))
        # An attachment has moved only if it and its note name the same account, this one or another. Anything else is a conflict, not a removal,
        # unless the row says that it is deleted, which only 1 does (`_flag`).
        adrift = {r["part"]: "its link to the note does not resolve" if r["unlinked"] else "it and its note do not share a known account" for r in db.execute(
            f"SELECT 'attachment ' || a.ZIDENTIFIER AS part, n.Z_PK IS NULL OR a.Z_ENT IS NOT :ICAttachment AS unlinked FROM {OBJECTS} a"
            f" LEFT JOIN {OBJECTS} n ON n.Z_PK = a.ZNOTE AND n.Z_ENT = :ICNote LEFT JOIN {OBJECTS} o ON o.Z_PK = n.ZACCOUNT7 AND o.Z_ENT = :ICAccount"
            " WHERE part IN (SELECT value FROM json_each(:parts)) AND (unlinked OR o.Z_PK IS NULL OR a.ZACCOUNT1 IS NOT o.Z_PK)"
            " AND a.ZMARKEDFORDELETION IS NOT 1", ask)}
        return [n for n in notes.values() if n["id"] not in unplaced], attachments, unplaced, mentioned | unplaced.keys(), adrift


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
    """What the store says about an attachment, its state, and its file if there is one."""
    _typed(row, TEXT, "uti", "title", "media_id", "generation", "filename", "fallback_image_gen", "fallback_pdf_gen")
    _typed(row, INT, "media_pk")
    uti, rendered, mime = row["uti"] or "", True, None
    if uti in DRAWINGS:
        parts, mime = ("FallbackImages", row["id"], row["fallback_image_gen"], "FallbackImage.png"), "image/png"
    elif uti.startswith("com.apple.paper.doc"):
        parts, mime = ("FallbackPDFs", row["id"], row["fallback_pdf_gen"], "FallbackPDF.pdf"), "application/pdf"
    else:
        parts, rendered, mime = ("Media", row["media_id"], row["generation"], row["filename"]), False, MIME.get(uti)
    told = {k: v for k, v in row.items() if k != "note_pk"} | {"marked_for_deletion": _flag(row, "marked_for_deletion"), "expected_relative_path": None,
                                                               "sha256": None, "byte_size": None}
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


def _apple_ms(row: dict, name: str) -> int | None:
    if row[name] is None:
        return None
    seconds = row[name] + APPLE_EPOCH_OFFSET_SECONDS
    if not YEARS[0] <= seconds < YEARS[1]:
        raise Unknown(f"{name}: out of range")
    return round(seconds * 1000)


def _note(row: dict, attachments: list[dict], base: Path, source: str, account_id: str, scan_ms: int) -> tuple[dict, dict, dict[str, str]]:
    """The record, its files, and the parts that are unknown (part → state). Raises Unknown when no honest record is possible."""
    _typed(row, TEXT, "title", "folder_id", "folder_title", "folder_owner")
    _typed(row, INT, "folder_type")
    _typed(row, NUMBER, "created_apple", "modified_apple")
    _typed(row, BLOB, "zdata")
    row = row | {k: _flag(row, k) for k in ("locked", "pinned", "marked_for_deletion")}
    created, modified = _apple_ms(row, "created_apple"), _apple_ms(row, "modified_apple")
    if created is None and modified is None:
        raise Unknown("no usable time")
    body = decode_raw_note_zdata_independently(row["zdata"], locked=row["locked"])
    if any(isinstance(v, int) and v >= 1 << 63 for v in body.values()):         # 64 bits are valid for the decoder, but no text is that long
        raise Unknown("body: a number is out of range")
    ids = [a["id"] for a in attachments]        # each names one part of the record and of the bookmark, where a bad character would stop every note
    if not all(_usable(i) for i in ids):
        raise Unknown("attachment: no usable id")
    if len(set(ids)) != len(ids):
        raise Unknown("attachment: two have the same id")
    read = [_attachment(base, account_id, a) for a in attachments]
    unknown = {f"attachment {told['id']}": told["state"] for told, _, _ in read if told["state"] in ("reference_missing", "local_file_missing")}
    if body["body_state"] not in ("readable_text", "empty_body", "locked_encrypted"):
        unknown["body"] = body["body_state"]
    record = _unchanged({
        "source": source, "kind": NOTES_KIND, "ext_id": row["id"], "t_event_ms": created if modified is None else modified, "t_captured_ms": scan_ms,
        "payload": {
            "account_id": account_id, "note_id": row["id"], "title": row["title"], "body": body.pop("live_text"), **body,
            "raw_zdata_bytes": None if row["zdata"] is None else len(row["zdata"]), "deleted_text_recoverable": False,
            "created_apple": row["created_apple"], "modified_apple": row["modified_apple"], "time_source": "created_apple" if modified is None else "modified_apple",
            **{k: bool(row[k]) for k in ("locked", "pinned", "has_server_record", "has_server_share", "has_replica_map")},
            "marked_for_deletion": row["marked_for_deletion"],
            "folder_id": row["folder_id"], "folder_title": row["folder_title"], "folder_owner": row["folder_owner"],
            "folder_trash": None if row["folder_id"] is None else row["folder_type"] == 1,
            "attachments": [told for told, _, _ in read]},
        "blobs": [blob for _, blob, _ in read if blob]})
    return record, {blob["sha256"]: (raw, blob["mime"]) for _, blob, raw in read if blob}, unknown


def _fingerprint(record: dict, key: bytes) -> str:
    """Of everything but the scan time. The id is part of it and the key is the device token, so the bookmark cannot be used to test guesses."""
    content = {k: v for k, v in record.items() if k != "t_captured_ms"}
    return hmac.new(key, json.dumps(content, sort_keys=True, ensure_ascii=False).encode(), "sha256").hexdigest()


def sync_apple_notes(client: Client, note_store_path: str | Path, *, source: str, account_id: str, now_ms: int, today: str, page_size: int = PAGE) -> dict:
    _named(source, account_id=account_id)
    path = Path(note_store_path)
    saved = saved_bookmark(client.exchange([source]), source)           # raises if the source is withheld: that is not a first run
    state = {"stuck": {}, "notes": {}, **saved.get(NOTES_STREAM, {})}
    known, stuck = state["notes"], dict(state["stuck"])
    if state.get("account_id", account_id) != account_id:
        _stop(client, source, saved, NOTES_STREAM, "account_id mismatch with the bookmark: paused until the identity is decided (#27)", today)
    try:
        notes, attachments, unplaced, mentioned, adrift = _read_notes(path, account_id, known, stuck)
    except (OSError, sqlite3.Error, SchemaDriftError, IdentityAmbiguityError) as e:         # unreadable, not empty
        _stop(client, source, saved, NOTES_STREAM, f"cannot read the note store: {type(e).__name__}: {getattr(e, 'strerror', None) or e}", today)
    scan_ms = max(now_ms, state.get("scan_ms", 0) + 1)      # a clock set back must not put this scan before the last one

    items = [Item(i, None, why) for i, why in sorted(unplaced.items())]
    token = client.headers["Authorization"].encode()
    for row in notes:
        note_id = row["id"]
        try:
            record, files, unknown = _note(row, attachments.get(row["pk"], []), path.parent, source, account_id, scan_ms)
        except Unknown as e:
            items.append(Item(note_id, None, str(e)))
            continue
        mark, before = _fingerprint(record, token), known.get(note_id)
        has = {f"attachment {a['id']}" for a in record["payload"]["attachments"] if a["sha256"]} | {"body"} - unknown.keys()
        # An id can be in several notes. If this note has a row with it, that row answers for its part, and an unresolved one elsewhere does not
        own = {f"attachment {a['id']}" for a in record["payload"]["attachments"]}
        unresolved = {part: how for part, how in adrift.items() if part not in own} | unknown
        worse = unresolved.keys() & set(before[2]) if before else set()     # the ledger has this part: the version it has stays current
        named = {part: how for part, how in unknown.items() if how != "local_file_missing"} | {part: unresolved[part] for part in worse}
        why = ", ".join(f"{part}: {how}" for part, how in sorted(named.items())) or None
        if worse or before and before[0] == mark:
            if why:
                items.append(Item(note_id, None, why))
            else:
                stuck.pop(note_id, None)                    # read, and the ledger has this one
        else:
            items.append(Item(note_id, record, why, files, [mark, record["t_event_ms"], sorted(has)]))
    for note_id in sorted(known.keys() - mentioned):
        items.append(Item(note_id, {"source": source, "kind": NOTES_KIND, "ext_id": note_id, "t_event_ms": known[note_id][1], "t_captured_ms": scan_ms,
                                    "gone": True, "payload": {}}))
    state = {k: v for k, v in state.items() if k != "down"} | {"account_id": account_id, "scan_ms": scan_ms}
    for note_id in sorted(stuck.keys() - mentioned - known.keys()):     # never delivered, and now it is gone
        state = _lose(state, 1, note_id, stuck[note_id], today)
    tried = {i.key for i in items}
    state["stuck"] = {k: v for k, v in stuck.items() if k in tried}

    def settle(state: dict, _items: list[Item], sent: list[Item]) -> dict:
        now = state["notes"] | {i.key: i.entry for i in sent}
        return {**state, "notes": {k: entry for k, entry in now.items() if entry}}

    return _run(client, source, saved, NOTES_STREAM, state, items, settle, today, page_size)
