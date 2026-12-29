"""Apple Notes snapshots (#52): the notes of one account as they are now, and one more version for every change a scan sees.

Not connected to anything yet: no command, no schedule, never run on a real store. `read_notes`, `described` and `judge` are what #41 verified on
synthetic stores. Its demonstration (evaluation/chronicle/adapter.py) imports them from here and adds the bytes of attachments, until #53 does.

Declaration
  Reads         the notes and folders of the one account that is named, and the names of their attachments, in a private copy of
                `NoteStore.sqlite`. No attachment file, not Contacts, not the iCloud account files. Who a note is shared with holds names, mail
                addresses and phone numbers of other people: only that it is shared is kept. Of other folders, only the id and whose notes are in
                them, to see if an id is used twice. Neither leaves this machine
  Permission    read access to the folder of `NoteStore.sqlite`. The ledger is asked first: a source that may not be collected or kept is not opened
  Backfill      the notes that exist now. The first scan of a note is the oldest text there will ever be: of deleted text the store keeps only
                the length (`tombstone_deleted_chars`), so `deleted_text_recoverable` is false
  Identity      `ZIDENTIFIER` within the account and the library (`Z_METADATA.Z_UUID`), see streams.py. Title, folder and account name are content.
                The account is the one whose `ZIDENTIFIER` is the declared text, character for character. Each kind of row has ids of its own: a
                folder, a media row or an attachment with the id of a note says nothing about the note, and none of them about an attachment that is
                gone. A row whose kind is not known, or that has the link only a note or only an attachment has, can still be the one with that id.
                If it has no usable id, it can be any that is not listed: each of those waits, because nothing says which one it is
  Modification  the content is compared on every run, so a move, a rename and a return to an earlier text are versions too. Several edits between
                two scans are seen once, in their last state. If another run changed the bookmark while the store was copied, this copy may be the
                older one: nothing is sent, and the next run copies again. The attachments of a note are a set, listed by their ids: a row that
                the store wrote again under another `Z_PK` is no change
  Folder        a note is in no folder only if its `ZFOLDER` is unset. If that leads to no folder, to one without a usable id, or to one whose id
                another folder has too, where the note is cannot be said: it is set aside like any note that cannot be placed. Folders of two accounts may
                have the same id, but only the notes in them show whose they are. So it is accepted only if one has notes of this account alone, and
                each of the others has notes, all of other known accounts. An empty or a mixed one proves nothing. If the notes of two such folders
                have changed places since the last version, both look as before, and that is not seen
  Unreadable    a value that cannot be kept as it is sets its note aside, and the others go on. A text or an attachment that the ledger has and
                this scan cannot read keeps the whole version the ledger has, also when something else in the note is new or another library was
                used in between. If the ledger never had it, the note is sent and says what is unknown. An author hint holds back nothing that can
                be read: it may never be readable again, and an edit that was seen would be lost with it. What is new is sent and says that the hint
                is unknown. It is not filled in from the version before, which keeps it in the history. If nothing else is new, nothing is sent and
                the version with the hint stays the last one. All of these are named in `stuck` and tried again on every run. A hint that the last
                version does not have and that can be read again is a new version. If `Z_PRIMARYKEY` does not give each kind of row that is read one
                number of its own, nothing is read: the rows of a wrong number look like a store without notes or folders. Nothing is read either
                if a row has no integer `Z_PK` of its own, or a column that links rows is not declared as an integer: a row could be taken for
                another one, also for one of another account. A store that cannot be read as a whole moves nothing, also when its library was
                recognized before that: the bookmark stays with the library of the last good scan and only `down` says why. A scan that was read
                counts, however many of its notes are in `stuck`
  Deletion      not decided here (#53). A note that a complete listing does not mention stays as it is in the ledger and is named in `missing`
  Time          `t_event_ms`: when the source says the note was modified, or created (`time_source`). `last_written_at`: the newest time inside the
                body. `t_captured_ms`: the scan, which orders the versions. A date that the text mentions is text
  Authors       hints of the last sync, not verified. A creator is not taken from a record that says it is of something else than a `Note`, or from
                an object that says it is no `CKRecordID`: that hint cannot be read. Who may have written (`possible_authors`) says nothing about
                who wrote last: the store was not shown to name that person, so `last_editor` is unknown. `replica_map_state` says of the map as a
                whole that it was `readable`, is `absent` or cannot be read: a body can list no device that this could be said of. The map has no
                order, the clock in the body has one
  Cost          one copy of the database and every note of the account on every run
  Upstream      the columns verified in docs/notes-fidelity.md. `Z_METADATA.Z_UUID` is how Core Data marks a store; not yet checked on a real one

Bookmark  {"notes": {"scan_ms", "notes": {id: [fingerprint without the hints, t_event_ms, [parts the ledger has], fingerprint of each of HINTS]},
          "missing": {id: scan_ms of the first scan without it}, "stuck", "lost", "down"}}, and what streams.py keeps. A part is `body`, `creator`,
          `replica_users` or `attachment <id>`. A library that is back starts with no notes here. Those it was left with are in `past`, and the
          ones that were not sent again since then are taken from there
"""

from __future__ import annotations

import hmac
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from collectors.apple_notes_format import MALFORMED, decode_raw_note_zdata_independently, record_creator, replica_users
from collectors.delivery import INT, NUMBER, PAGE, TEXT, Item, Unknown, deliver, lose, typed, unchanged
from collectors.sqlite_snapshot import UNREADABLE, IdentityAmbiguityError, SchemaDriftError, columns, snapshot
from collectors.streams import Found, before_reading, open_stream
from local_helper.client import Client, storable

KIND, STREAM = "apple_notes.note", "notes"
INCOMPLETE = "it is not listed, but the listing may not be complete"
OBJECTS = "ZICCLOUDSYNCINGOBJECT"
# table → its columns that name a row of OBJECTS by its Z_PK, or a kind of row by its number
LINKS = {"ZICNOTEDATA": ("ZNOTE",), OBJECTS: ("Z_ENT", "ZACCOUNT7", "ZFOLDER", "ZNOTE", "ZACCOUNT1", "ZMEDIA")}
EPOCH = 978_307_200                             # 2001-01-01 UTC in Unix seconds
YEARS = (-62_104_060_800, 253_370_764_800)      # 0002-01-01 to 9999-01-01 in Unix seconds: the times a record can have
# part → the fields of the payload that it fills. The bookmark has this order
HINTS = {"creator": ("creator",), "replica_users": ("replica_map_state", "possible_authors")}

log = logging.getLogger("collectors.apple_notes")


# ───────────── the store ─────────────

def usable(item_id: Any) -> bool:
    return isinstance(item_id, str) and bool(item_id.strip()) and storable(item_id) == item_id and len(item_id) <= 500


def flag(row: dict, name: str) -> bool:
    """Unset is no, and only 1 is yes. Any other value does not say that something was deleted or locked."""
    if row[name] not in (None, 0, 1):
        raise Unknown(f"{name}: not 0, 1 or unset")
    return bool(row[name])


def _joinable(db: sqlite3.Connection) -> None:
    """What every join relies on: a row has an integer Z_PK that no other row has, and a link that equals it is that integer. Only a column that
    is declared as an integer keeps no number as text. The keys are counted, because a declared primary key can still be unset or text."""
    for table, links in LINKS.items():
        kinds = {r["name"]: r["type"].upper() for r in db.execute(f"PRAGMA table_info({table})")}
        if bad := [name for name in links if "INT" not in kinds[name]]:        # how SQLite itself tells an integer column
            raise SchemaDriftError(f"{table} does not declare {', '.join(bad)} as an integer")
    rows, keys = db.execute(f"SELECT COUNT(*), COUNT(DISTINCT CASE typeof(Z_PK) WHEN 'integer' THEN Z_PK END) FROM {OBJECTS}").fetchone()
    if rows != keys:
        raise IdentityAmbiguityError(f"{OBJECTS}: not every row has an integer Z_PK of its own")


def _entities(db: sqlite3.Connection, *names: str) -> dict[str, int]:
    """The number that marks the rows of each kind that has one number of its own. These kinds must have one. Others may be registered in any way."""
    columns(db, "Z_PRIMARYKEY", "Z_ENT", "Z_NAME")
    rows = [(r["Z_NAME"], r["Z_ENT"]) for r in db.execute("SELECT Z_NAME, Z_ENT FROM Z_PRIMARYKEY")]
    kinds, numbers = [kind for kind, _ in rows], [number for _, number in rows]
    found = {kind: number for kind, number in rows
             if isinstance(kind, str) and type(number) is int and kinds.count(kind) == numbers.count(number) == 1}
    if bad := sorted(set(names) - found.keys()):
        raise SchemaDriftError(f"Z_PRIMARYKEY does not give one number of its own to {', '.join(bad)}")
    return found


def _can_be(kind: str, row: str, link: str) -> str:
    """SQL: this row is of the kind, or it cannot be ruled out: its number is that of no known kind, or it has the link that only this kind has.
    Any other row has ids of another kind, so an id that is the same is no conflict and no trace of the one that is looked for."""
    return f"({row}.Z_ENT IS :{kind} OR {row}.{link} IS NOT NULL OR ({row}.Z_ENT IN (SELECT value FROM json_each(:kinds))) IS NOT 1)"


def _accounts(db: sqlite3.Connection, entity: int, account_id: str) -> list[int]:
    """The rows of the accounts with exactly this id. Compared here: in SQL the column decides what is equal, and that can be text in another case."""
    rows = db.execute(f"SELECT Z_PK, ZIDENTIFIER FROM {OBJECTS} WHERE Z_ENT = ?", (entity,))
    return [r["Z_PK"] for r in rows if r["ZIDENTIFIER"] == account_id] if usable(account_id) else []


def read_notes(db: sqlite3.Connection, account_id: str, known: dict[str, list], stuck: dict[str, str]) -> tuple[list[dict], dict[str, str], set[str]]:
    """The notes of the account, its notes that cannot be placed now (id → why), and every note id that may still exist.
    With each note: `attachments`, and `adrift`, the attachments the ledger has with it that are in the store but not surely with any note (part → why)."""
    seen = known.keys() | stuck.keys()          # a row said that these belong to the account when they were delivered or set aside
    columns(db, "ZICNOTEDATA", "Z_PK", "ZNOTE", "ZDATA")
    columns(db, OBJECTS, "Z_PK", "Z_ENT", "ZIDENTIFIER", "ZMARKEDFORDELETION", "ZTITLE1", "ZCREATIONDATE3", "ZMODIFICATIONDATE1", "ZISPASSWORDPROTECTED",
             "ZISPINNED", "ZFOLDER", "ZACCOUNT7", "ZREPLICAIDTOUSERIDDICTDATA", "ZSERVERRECORDDATA", "ZSERVERSHAREDATA", "ZTITLE2", "ZFOLDERTYPE",
             "ZZONEOWNERNAME", "ZNOTE", "ZTYPEUTI", "ZTITLE", "ZMEDIA", "ZACCOUNT1", "ZFILENAME", "ZGENERATION1", "ZFALLBACKIMAGEGENERATION",
             "ZFALLBACKPDFGENERATION")
    _joinable(db)
    entity = _entities(db, "ICNote", "ICAccount", "ICFolder", "ICAttachment", "ICMedia")
    accounts = _accounts(db, entity["ICAccount"], account_id)
    if len(accounts) != 1:
        raise IdentityAmbiguityError(f"{len(accounts)} accounts have the declared account_id")
    ask = {**entity, "kinds": json.dumps(sorted(entity.values())), "account": accounts[0]}

    # Who owns what comes first. Content is read only for what belongs to the account, and only its ids can reach the bookmark. Every row that can be
    # a note is listed here, and what its id says is decided below: a query for certain ids would not show that a row has none.
    mine = f"SELECT Z_PK FROM {OBJECTS} WHERE Z_ENT = :ICNote AND ZACCOUNT7 = :account"
    ours, unowned, elsewhere = [], [], []
    for r in db.execute(f"SELECT n.ZIDENTIFIER AS id, n.Z_ENT = :ICNote AS is_note, a.Z_PK AS account FROM {OBJECTS} n"
                        f" LEFT JOIN {OBJECTS} a ON a.Z_PK = n.ZACCOUNT7 AND a.Z_ENT = :ICAccount"
                        f" WHERE {_can_be('ICNote', 'n', 'ZACCOUNT7')}", ask):
        (unowned if not r["is_note"] or r["account"] is None else ours if r["account"] == ask["account"] else elsewhere).append(r["id"])
    if not all(usable(i) for i in ours):
        raise IdentityAmbiguityError("a note has no usable ZIDENTIFIER, so the listing is not complete")
    if len(set(ours)) != len(ours):
        raise IdentityAmbiguityError("two notes have the same ZIDENTIFIER")
    its_own = seen | set(ours)
    unplaced = {i: "it is listed under another account" for i in elsewhere if i in seen and i not in ours}
    unplaced |= {i: "its ZIDENTIFIER is not unique" if i in ours else "it cannot be placed in an account" for i in unowned if i in its_own}
    mentioned = {i for i in ours + unowned + elsewhere if isinstance(i, str)}
    if not all(usable(i) for i in unowned):        # such a row can be any note that is missing, so none of them is known to be gone
        unplaced |= {i: INCOMPLETE for i in seen - mentioned}
    if strangers := sum(i not in its_own for i in unowned):         # or rows that can be one: nothing shows whose they are, so only this machine is told
        log.warning("%d notes without a known account were left out", strangers)

    foreign = {r["ZNOTE"] for r in db.execute(
        f"SELECT ZNOTE FROM {OBJECTS} WHERE Z_ENT = :ICAttachment AND ZACCOUNT1 IS NOT :account AND ZNOTE IN ({mine})", ask)}
    # A folder names no account. For each one with an id: 1 if all notes in it are the account's, 0 if all are of other known accounts, else None
    whose: dict[Any, list[int | None]] = {}
    for r in db.execute(
            "SELECT f.ZIDENTIFIER AS id, CASE COUNT(*) WHEN SUM(a.Z_PK = :account) THEN 1 WHEN SUM(a.Z_PK <> :account) THEN 0 END AS ours"
            f" FROM {OBJECTS} f LEFT JOIN {OBJECTS} n ON n.ZFOLDER = f.Z_PK AND n.Z_ENT = :ICNote"
            f" LEFT JOIN {OBJECTS} a ON a.Z_PK = n.ZACCOUNT7 AND a.Z_ENT = :ICAccount WHERE f.Z_ENT = :ICFolder GROUP BY f.Z_PK", ask):
        whose.setdefault(r["id"], []).append(r["ours"])
    notes: dict[int, dict] = {}
    for r in db.execute(
            "SELECT n.Z_PK AS pk, n.ZIDENTIFIER AS id, n.ZTITLE1 AS title, n.ZMARKEDFORDELETION AS marked_for_deletion, n.ZCREATIONDATE3 AS created_apple,"
            " n.ZMODIFICATIONDATE1 AS modified_apple, n.ZISPASSWORDPROTECTED AS locked, n.ZISPINNED AS pinned,"
            " n.ZFOLDER IS NOT NULL AS in_folder, f.Z_PK AS folder_pk, f.ZIDENTIFIER AS folder_id,"
            " f.ZTITLE2 AS folder_title, f.ZFOLDERTYPE AS folder_type, f.ZZONEOWNERNAME AS folder_owner, d.ZDATA AS zdata,"
            " n.ZSERVERRECORDDATA AS server_record, n.ZREPLICAIDTOUSERIDDICTDATA AS replica_users, n.ZSERVERSHAREDATA IS NOT NULL AS has_server_share"
            f" FROM {OBJECTS} n LEFT JOIN ZICNOTEDATA d ON d.ZNOTE = n.Z_PK"
            f" LEFT JOIN {OBJECTS} f ON f.Z_PK = n.ZFOLDER AND f.Z_ENT = :ICFolder WHERE n.Z_PK IN ({mine}) ORDER BY n.Z_PK", ask):
        if r["pk"] in foreign:
            unplaced[r["id"]] = "an attachment does not belong to the account"
        elif r["pk"] in notes:
            unplaced[r["id"]] = "it has two bodies"
        elif r["in_folder"] and not usable(r["folder_id"]):
            unplaced[r["id"]] = "its link to the folder does not resolve" if r["folder_pk"] is None else "its folder has no usable ZIDENTIFIER"
        elif r["in_folder"] and len(same := whose[r["folder_id"]]) > 1 and (None in same or sum(same) != 1):
            unplaced[r["id"]] = "the ZIDENTIFIER of its folder is not unique"
        notes[r["pk"]] = dict(r) | {"attachments": []}
    # The rows of the attachments have no order: Z_PK is only where the store put them. They are read in the order of their ids, which `described`
    # checks to be unique. By their bytes, because the column can call two ids equal
    for r in db.execute(
            "SELECT a.ZNOTE AS note_pk, a.ZIDENTIFIER AS id, a.ZTYPEUTI AS uti, a.ZTITLE AS title, a.ZMARKEDFORDELETION AS marked_for_deletion,"
            " a.ZMEDIA AS media_pk, m.ZIDENTIFIER AS media_id, m.ZGENERATION1 AS generation, m.ZFILENAME AS filename,"
            f" a.ZFALLBACKIMAGEGENERATION AS fallback_image_gen, a.ZFALLBACKPDFGENERATION AS fallback_pdf_gen FROM {OBJECTS} a"
            f" LEFT JOIN {OBJECTS} m ON m.Z_PK = a.ZMEDIA AND m.Z_ENT = :ICMedia"
            f" WHERE a.Z_ENT = :ICAttachment AND a.ZACCOUNT1 = :account AND a.ZNOTE IN ({mine}) ORDER BY CAST(a.ZIDENTIFIER AS BLOB)", ask):
        notes[r["note_pk"]]["attachments"].append(dict(r))
    # An attachment has moved only if it and its note name the same account, this one or another. Anything else is a conflict, not a removal,
    # unless the row is an attachment and says that it is deleted, which only 1 does (`flag`). As with the notes, the ids are looked at afterwards.
    conflicts = {r["id"]: "its link to the note does not resolve" if r["unlinked"] else "it and its note do not share a known account" for r in db.execute(
        f"SELECT a.ZIDENTIFIER AS id, n.Z_PK IS NULL OR a.Z_ENT IS NOT :ICAttachment AS unlinked FROM {OBJECTS} a"
        f" LEFT JOIN {OBJECTS} n ON n.Z_PK = a.ZNOTE AND n.Z_ENT = :ICNote LEFT JOIN {OBJECTS} o ON o.Z_PK = n.ZACCOUNT7 AND o.Z_ENT = :ICAccount"
        f" WHERE {_can_be('ICAttachment', 'a', 'ZNOTE')} AND (unlinked OR o.Z_PK IS NULL OR a.ZACCOUNT1 IS NOT o.Z_PK)"
        " AND (a.Z_ENT IS NOT :ICAttachment OR a.ZMARKEDFORDELETION IS NOT 1)", ask)}
    adrift = {f"attachment {i}": why for i, why in conflicts.items() if usable(i)}
    nameless = not all(usable(i) for i in conflicts)        # such a row can be any attachment that a note misses
    # An id can be in several notes. If this note has a row with it, that row answers for its part, and an unresolved one elsewhere does not
    for note in notes.values():
        own = {f"attachment {a['id']}" for a in note["attachments"]}
        misses = [part for part in known.get(note["id"], (None, None, ()))[2] if part.startswith("attachment ") and part not in own]
        note["adrift"] = {part: adrift.get(part, INCOMPLETE) for part in misses if nameless or part in adrift}
    return [n for n in notes.values() if n["id"] not in unplaced], unplaced, mentioned | unplaced.keys()


# ───────────── one note ─────────────

def _apple_ms(row: dict, name: str) -> int | None:
    if row[name] is None:
        return None
    seconds = row[name] + EPOCH
    if not YEARS[0] <= seconds < YEARS[1]:
        raise Unknown(f"{name}: out of range")
    return round(seconds * 1000)


def described(row: dict) -> tuple[int, dict, dict[str, str]]:
    """When it happened, what the store says about the note, and its body if that is unknown (part → state). Nothing is converted or cleaned:
    raises Unknown when no honest record is possible. The ids of the attachments are checked here, what is said about each is up to the caller.
    The id of the folder was checked by `read_notes`: None is no folder."""
    typed(row, TEXT, "title", "folder_title", "folder_owner")
    typed(row, INT, "folder_type")
    typed(row, NUMBER, "created_apple", "modified_apple")
    typed(row, (bytes, type(None)), "zdata")
    marks = {k: flag(row, k) for k in ("locked", "pinned", "marked_for_deletion")}
    created, modified = _apple_ms(row, "created_apple"), _apple_ms(row, "modified_apple")
    if created is None and modified is None:
        raise Unknown("no usable time")
    body = decode_raw_note_zdata_independently(row["zdata"], locked=marks["locked"])
    if any(isinstance(v, int) and v >= 1 << 63 for v in body.values()):         # 64 bits are valid for the decoder, but no text is that long
        raise Unknown("body: a number is out of range")
    ids = [a["id"] for a in row["attachments"]]     # each names one part of the record and of the bookmark, where a bad character would stop every note
    if not all(usable(i) for i in ids):
        raise Unknown("attachment: no usable id")
    if len(set(ids)) != len(ids):
        raise Unknown("attachment: two have the same id")
    return created if modified is None else modified, {
        "note_id": row["id"], "title": row["title"], "body": body.pop("live_text"), **body,
        "raw_zdata_bytes": None if row["zdata"] is None else len(row["zdata"]), "deleted_text_recoverable": False,
        "created_apple": row["created_apple"], "modified_apple": row["modified_apple"], "time_source": "created_apple" if modified is None else "modified_apple",
        **marks, "has_server_record": row["server_record"] is not None, "has_server_share": bool(row["has_server_share"]),
        "has_replica_map": row["replica_users"] is not None,
        "folder_id": row["folder_id"], "folder_title": row["folder_title"], "folder_owner": row["folder_owner"],
        "folder_trash": None if row["folder_id"] is None else row["folder_type"] == 1,
    }, {} if body["body_state"] in ("readable_text", "empty_body", "locked_encrypted") else {"body": body["body_state"]}


def judge(note_id: str, record: dict, parts: set[str], unknown: dict[str, str], adrift: dict[str, str], before: list | None, key: bytes,
          files: dict | None = None) -> Item | None:
    """What to deliver for a note that was read, None if the ledger has exactly this. `parts`: what the record holds. `unknown`: what it could not
    say (part → state). `adrift`: the same, but it only matters if the ledger has that part. A part the ledger has and this scan does not know keeps
    the version that is there, so the item has no record. One of HINTS does so only if all the rest is the same."""
    held = set(before[2]) if before else set()
    unknown = {part: how for part, how in adrift.items() if part in held} | unknown
    why = ", ".join(f"{part}: {how}" for part, how in sorted(unknown.items())) or None
    lost, (mark, *hints) = held & unknown.keys(), _fingerprints(record, key)
    same = before and before[0] == mark and all(part in lost or was == now for part, was, now in zip(HINTS, before[3:], hints))
    if same or lost - HINTS.keys():
        return Item(note_id, None, why) if why else None
    return Item(note_id, record, why, files or {}, [mark, record["t_event_ms"], sorted(parts), *hints])


def _fingerprints(record: dict, key: bytes) -> list[str]:
    """Of everything but the scan time: the record without the fields of HINTS, then what each hint says (#41 has none). The id is part of
    every one and the key is the device token, so the bookmark cannot be used to test guesses or to see that two notes have the same author."""
    rest = {k: v for k, v in record.items() if k != "t_captured_ms"} | {"payload": dict(record["payload"])}
    hints = [[rest["payload"].pop(field) for field in fields if field in rest["payload"]] for fields in HINTS.values()]
    return [hmac.new(key, json.dumps(content, sort_keys=True, ensure_ascii=False).encode(), "sha256").hexdigest()
            for content in (rest, *([record["ext_id"], *said] for said in hints if said))]


# ───────────── the collector ─────────────

def _found(db: sqlite3.Connection, account_id: str) -> Found:
    """Both are read from the store. None is what it does not say, or says twice."""
    marks = [r["Z_UUID"] for r in db.execute("SELECT Z_UUID FROM Z_METADATA")] if "Z_UUID" in columns(db, "Z_METADATA") else []
    try:
        accounts = _accounts(db, _entities(db, "ICAccount")["ICAccount"], account_id)
    except SchemaDriftError as e:           # which rows are accounts is not known. The library may well be, so this must not end as "unknown library"
        log.warning("cannot tell the account: %s", e)
        accounts = []
    # ids_hold: the position is a set of ids, not a point to go on from. Every note is read and compared on every run, so none can hide behind it
    return Found(account_id if len(accounts) == 1 else None, marks[0] if len(marks) == 1 and usable(marks[0]) else None, lambda _: True)


def _authors(row: dict, payload: dict) -> tuple[dict, dict[str, str | None]]:
    """Who made the note and who may have written in it, and the hints that are there (part → None, or why it cannot be read). `source` says where
    a user id comes from, or why there is none (docs/notes-fidelity.md 2.4). `in_clock`: the body lists this device, None if the body was not read.
    Devices are in the order of the clock. The others are only in the map, which is a dictionary, so they are sorted."""
    creator, said_by, users, unmapped, state = None, "unknown", {}, "unknown_unmapped_replica", "absent"
    hints: dict[str, str | None] = {}
    if row["server_record"] is not None:
        try:
            creator, said_by, hints["creator"] = record_creator(row["server_record"]), "cloudkit_creator_hint", None
        except MALFORMED:
            said_by = hints["creator"] = "parse_error_unknown"
    if row["replica_users"] is not None:
        try:
            users, state, hints["replica_users"] = replica_users(row["replica_users"]), "readable", None
        except MALFORMED:
            unmapped = state = hints["replica_users"] = "parse_error_unknown"
    replicas, absent = payload["replica_uuids"], False if payload["body_state"] in ("readable_text", "empty_body") else None
    devices = [(r, True) for r in replicas] + [(r, absent) for r in sorted(users.keys() - set(replicas))]
    return {"creator": {"user_id": creator, "source": said_by}, "replica_map_state": state,
            "possible_authors": [{"replica": r, "user_id": users.get(r), "source": "replica_map_hint" if r in users else unmapped, "in_clock": listed}
                                 for r, listed in devices],
            "last_editor": {"user_id": None, "source": "unknown"}}, hints


def _attachment(row: dict) -> dict:
    """That it is there. Its bytes and their state are #53."""
    typed(row, TEXT, "uti", "title")
    return {"id": row["id"], "uti": row["uti"], "title": row["title"], "marked_for_deletion": flag(row, "marked_for_deletion"), "state": "not_collected"}


def sync(client: Client, note_store: str | Path, *, source: str, account_id: str, now_ms: int, today: str, page: int = PAGE) -> dict:
    """One scan. Raises Pending when the stream has to wait or the store cannot be read, UploadError when the ledger refuses."""
    before = before_reading(client, source, STREAM)         # raises if the source may not be collected, kept or continued: then nothing is opened
    found = Found(account_id, None, lambda _: None)         # all that is known until the store is read
    try:
        with snapshot(Path(note_store)) as db:
            found = _found(db, account_id)
            stream = open_stream(client, source, STREAM, found, today, before=before)
            # A library that is back is sent from the start again. Until a note is, the ledger has what the library was left with. Oldest scan first
            scans = sorted((p for p in (*stream.unreached, stream.state) if "scan_ms" in p), key=lambda p: p["scan_ms"])
            done, stuck = stream.state.get("notes", {}), dict(stream.state.get("stuck", {}))
            known = {i: entry for p in scans for i, entry in p["notes"].items()}
            notes, unplaced, mentioned = read_notes(db, account_id, known, stuck)
    except UNREADABLE as e:         # raises Pending, whether the stream was open or not. What was found is not saved: nothing of it was read
        open_stream(client, source, STREAM, found, today, before=before,
                    unreadable=f"cannot read the note store: {type(e).__name__}: {getattr(e, 'strerror', None) or e}")

    # a clock set back must not put this scan before the last one, also not before the last one of a library that is back
    scan_ms = max([now_ms, *(p["scan_ms"] + 1 for p in scans)])
    key = client.headers["Authorization"].encode()
    items = [Item(i, None, why) for i, why in sorted(unplaced.items())]
    for row in notes:
        note_id = row["id"]
        try:
            t_event_ms, payload, unknown = described(row)
            attachments = [_attachment(a) for a in row["attachments"]]
            authors, hints = _authors(row, payload)
            record = unchanged({"source": source, "kind": KIND, "ext_id": stream.ext_id(note_id), "t_event_ms": t_event_ms, "t_captured_ms": scan_ms,
                                "payload": {"account_id": account_id, "library_id": found.library, **payload, "attachments": attachments, **authors}})
        except Unknown as e:
            items.append(Item(note_id, None, str(e)))
            continue
        unknown |= {part: why for part, why in hints.items() if why}
        parts = {"body", *hints, *(f"attachment {a['id']}" for a in attachments)} - unknown.keys()
        last = known.get(note_id)
        if last and note_id not in done and not {*unknown, *row["adrift"]} & set(last[2]):
            last = None                                     # the library is back, and all that the ledger has of this note can be read: sent again
        if item := judge(note_id, record, parts, unknown, row["adrift"], last, key):
            items.append(item)
        else:
            stuck.pop(note_id, None)                    # read, and the ledger has this one

    since, tried = scans[-1]["missing"] if scans else {}, {i.key for i in items}
    state = {k: v for k, v in stream.state.items() if k != "down"} | {
        "scan_ms": scan_ms, "notes": done, "missing": {i: since.get(i, scan_ms) for i in sorted(known.keys() - mentioned)}}
    for note_id in sorted(stuck.keys() - mentioned - known.keys()):     # never delivered, and not listed any more
        state = lose(state, 1, note_id, stuck[note_id], today)
    state["stuck"] = {i: why for i, why in stuck.items() if i in tried}

    def settle(state: dict, _items: list[Item], sent: list[Item]) -> dict:
        return {**state, "notes": state["notes"] | {i.key: i.entry for i in sent}}

    return {**deliver(stream.save, state, items, settle, today, page), "missing": len(state["missing"])}
