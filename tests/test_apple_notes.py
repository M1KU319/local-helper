"""#52: Apple Notes snapshots through collectors/streams.py (collectors/apple_notes.py). Every note, name and address is invented.

Real: the collector and what it uses of collectors/, the client, and through `Ledger` of tests/test_stream_identity.py the batch parser, the condition on
the bookmark, the owner's confirmation, the permission rules and the version rules. Faked: storage, in memory. No real note store is opened.
What only the real service and database can show is not covered here.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_apple_notes.py"""

from __future__ import annotations

import ast
import hashlib
import json
import plistlib
import shutil
import sqlite3
from pathlib import Path

import httpx
import pytest
from test_sqlite_snapshot import ALIASES, REFUSED, alone, half_written
from test_stream_identity import Ledger

from collectors import apple_notes
from collectors.apple_notes_format import record_creator
from collectors.delivery import Item, deliver, lose
from collectors.drain import NotNow
from collectors.streams import Pending
from evaluation.chronicle.notes_fidelity import (NOON, REPLICA_SAM_PHONE, REPLICA_UNKNOWN_A, REPLICA_UNKNOWN_B, REPLICA_YOU_MAC, USER_SAM, USER_YOU,
                                                 _init_notes_schema, _insert_obj, build_primary_notes_fixture, encode_cloud_record, encode_keyed_archive,
                                                 encode_note_zdata, encode_replica_users, read_raw_apple_notes, unix_to_apple)
from local_helper import query
from local_helper.authorization import ACCESS, ANY, COLLECT, DENY, HERE, RETAIN, REVOKE
from local_helper.client import Client, UploadError

DAY, NEXT_DAY, SCAN = "2026-12-09", "2026-12-10", 1_796_810_400_000
SOURCE, OTHER = "mac:apple-notes:one", "mac:apple-notes:two"
ACCOUNT, SECOND = "ACCOUNT-SYNTH-1", "ACCOUNT-SYNTH-2"
A, B = "11111111-0000-4000-8000-00000000000A", "22222222-0000-4000-8000-00000000000B"       # marks of two libraries
OBJ = "ZICCLOUDSYNCINGOBJECT"
KINDS = {"ICAttachment": 5, "ICMedia": 11, "ICNote": 12, "ICAccount": 14, "ICFolder": 15}           # the kinds of rows that are read, and their numbers
UNREADABLE = {"NOTE-CORRUPT-ZDATA", "NOTE-ZERO-LEN-ZDATA", "NOTE-MISSING-DATA", "NOTE-EMPTY-GZIP-ZDATA", "NOTE-UNREADABLE-NO-DOC"}


def body(text: str) -> bytes:
    return encode_note_zdata([REPLICA_YOU_MAC], [{"text": text, "replica": 1, "at": NOON}] if text else [])


class Store:
    """A synthetic note store: two accounts, two folders, the notes the test adds. Each run is one second later."""

    def __init__(self, path: Path, ledger: Ledger, born: str | None = A) -> None:
        self.path, self.ledger, self.client, self.runs = path, ledger, ledger.client(), 0
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(path)
            with db:
                _init_notes_schema(db)
                for pk, account in ((1, ACCOUNT), (2, SECOND)):
                    _insert_obj(db, {"Z_PK": pk, "Z_ENT": 14, "ZIDENTIFIER": account})
                for pk, folder, title in ((3, "FOLDER-1", "Ideas"), (4, "FOLDER-2", "Plans")):
                    _insert_obj(db, {"Z_PK": pk, "Z_ENT": 15, "ZIDENTIFIER": folder, "ZTITLE2": title, "ZFOLDERTYPE": 0})
            db.close()
        self.sql("CREATE TABLE Z_METADATA (Z_VERSION INTEGER PRIMARY KEY, Z_UUID VARCHAR(255), Z_PLIST BLOB)")
        if born:
            self.sql("INSERT INTO Z_METADATA (Z_UUID) VALUES (?)", born)

    def sql(self, statement: str, *values) -> None:
        db = sqlite3.connect(self.path)
        with db:
            db.execute(statement, values)
        db.close()

    def note(self, pk: int, title: str, text: str, account: int = 1, **columns) -> str:
        db = sqlite3.connect(self.path)
        with db:
            _insert_obj(db, {"Z_PK": pk, "Z_ENT": 12, "ZIDENTIFIER": f"NOTE-{pk}", "ZTITLE1": title, "ZACCOUNT7": account, "ZFOLDER": 3, "ZMARKEDFORDELETION": 0,
                             "ZISPASSWORDPROTECTED": 0, "ZCREATIONDATE3": unix_to_apple(NOON), "ZMODIFICATIONDATE1": unix_to_apple(NOON + pk), **columns})
            db.execute("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (?, ?)", (pk, body(text)))
        db.close()
        return f"NOTE-{pk}"

    def write(self, pk: int, text: str | bytes, modified: int | None = None) -> None:
        self.sql("UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = ?", text if isinstance(text, bytes) else body(text), pk)
        if modified is not None:
            self.sql(f"UPDATE {OBJ} SET ZMODIFICATIONDATE1 = ? WHERE Z_PK = ?", unix_to_apple(modified), pk)

    def scan(self, **over) -> dict:
        self.runs += 1
        return apple_notes.sync(over.pop("client", self.client), over.pop("path", self.path), **{
            "source": SOURCE, "account_id": ACCOUNT, "now_ms": SCAN + self.runs * 1000, "today": DAY} | over)

    def start(self, **over) -> dict:
        """The first run of a source asks, the owner confirms, the next one delivers."""
        with pytest.raises(Pending) as e:
            self.scan(**over)
        self.ledger.confirm(*e.value.ask)
        return self.scan(**over)

    @property
    def mark(self) -> dict:
        return self.ledger.cursors[SOURCE]["notes"]


@pytest.fixture()
def ledger() -> Ledger:
    return Ledger()


@pytest.fixture()
def store(ledger, tmp_path) -> Store:
    return Store(tmp_path / "notes" / "NoteStore.sqlite", ledger)


def versions(ledger: Ledger, note_id: str, library: str = A, source: str = SOURCE) -> list[tuple[int, dict]]:
    """Each stored version of a note: when it was observed and its payload, oldest first. The identity is computed here, not taken from the collector."""
    digest = lambda text: hashlib.sha256(text.encode()).hexdigest()[:16]
    held = ledger.rows.get((source, "apple_notes.note", f"{digest(json.dumps([digest(library), 'notes']))}:{note_id}"), [])
    return [(round(said.t.timestamp() * 1000), payload) for said, payload in held]


def texts(ledger: Ledger, note_id: str, **over) -> list[str | None]:
    return [p["body"] for _, p in versions(ledger, note_id, **over)]


def counts(new: int = 0, same: int = 0, refused: int = 0, stuck: int = 0, lost: int = 0, missing: int = 0) -> dict:
    return {"new": new, "same": same, "refused": refused, "stuck": stuck, "lost": lost, "missing": missing}


def held(ledger: Ledger) -> str:
    return json.dumps([[*k, p] for k, v in ledger.rows.items() for _, p in v])


def compare_ids_by(store, collation: str) -> None:
    """From now on SQL finds an id also by what this collation calls equal. The ids themselves stay as they are."""
    for change in ("RENAME COLUMN ZIDENTIFIER TO ZWAS", f"ADD COLUMN ZIDENTIFIER VARCHAR COLLATE {collation}"):
        store.sql(f"ALTER TABLE {OBJ} {change}")
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ZWAS")


def redeclare(store, table: str = OBJ, order: str = "Z_PK", **declared: str) -> None:
    """The same rows, put in this order into a table that declares these columns in another way. Nothing makes Z_PK unique any more."""
    db = sqlite3.connect(store.path)
    with db:
        kinds = {name: kind for _, name, kind, *_ in db.execute(f"PRAGMA table_info({table})")} | declared
        db.execute(f"ALTER TABLE {table} RENAME TO WAS")
        db.execute(f"CREATE TABLE {table} ({', '.join(f'{name} {kind}' for name, kind in kinds.items())})")
        db.execute(f"INSERT INTO {table} SELECT * FROM WAS ORDER BY {order}")
        db.execute("DROP TABLE WAS")
    db.close()


def rebuild(store, pk: int) -> int:
    """The store writes this row again: the same in every column but Z_PK, which SQLite gives out, and what links to it follows. Returns the new one."""
    db = sqlite3.connect(store.path)
    with db:
        names = ", ".join(name for _, name, *_ in db.execute(f"PRAGMA table_info({OBJ})") if name != "Z_PK")
        row = db.execute(f"SELECT {names} FROM {OBJ} WHERE Z_PK = ?", (pk,)).fetchone()
        db.execute(f"DELETE FROM {OBJ} WHERE Z_PK = ?", (pk,))
        now = db.execute(f"INSERT INTO {OBJ} ({names}) VALUES ({', '.join('?' * len(row))})", row).lastrowid
        for table, link in LINKS:
            if link != "Z_ENT":                                                 # the number of a kind, not of a row
                db.execute(f"UPDATE {table} SET {link} = ? WHERE {link} = ?", (now, pk))
    db.close()
    assert now != pk
    return now


def waits(store: Store, why: str, error: type = Pending, **over) -> Exception:
    """The run ends with an error. No version is stored and no position moves."""
    rows, cursors = held(store.ledger), json.loads(json.dumps(store.ledger.cursors))
    with pytest.raises(error, match=why) as e:
        store.scan(**over)
    after = json.loads(json.dumps(store.ledger.cursors))
    for state in (cursors, after):
        state.get(SOURCE, {}).get("notes", {}).pop("down", None)
    assert after == cursors and held(store.ledger) == rows
    return e.value


# ───────────── the first observation ─────────────

def test_the_first_scan_keeps_every_note_and_claims_no_earlier_text(ledger, tmp_path):
    s = Store(Path(build_primary_notes_fixture(tmp_path / "primary")["note_store_path"]), ledger)
    assert s.start(page=4) == counts(new=15, stuck=5)
    raw = {n["id"]: n for n in read_raw_apple_notes(s.path)["notes"]}
    for note_id, expected in raw.items():
        (seen, got), = versions(ledger, note_id)
        for field in ("title", "created_apple", "modified_apple", "locked", "pinned", "marked_for_deletion", "folder_id", "folder_title", "folder_owner", "folder_trash"):
            assert got[field] == expected[field], (note_id, field)
        said = expected["raw_body_analysis"]
        assert (got["body"], got["body_state"], got["tombstone_deleted_chars"]) == (said["live_text"], said["body_state"], said["tombstone_deleted_chars"])
        assert (got["account_id"], got["library_id"], got["note_id"], seen) == (ACCOUNT, A, note_id, s.mark["scan_ms"])
        assert [a["id"] for a in got["attachments"]] == sorted(a["id"] for a in expected["raw_attachments"])     # the reader has them by row
        assert {a["state"] for a in got["attachments"]} <= {"not_collected"}

    # written out here, because the reader above has the same decoder
    first = {i: versions(ledger, i)[0][1] for i in raw}
    assert first["NOTE-SHARED-EDITS"]["body"] == ("Shared Architecture Note\nKeep originals in ledger.\nVerify snapshot + WAL\nCheck cloud files\n"
                                                  "\ufffc\n\ufffc\n\ufffc\nTag \ufffc")
    assert [first["NOTE-SHARED-EDITS"][k] for k in ("tombstone_count", "tombstone_deleted_chars", "last_written_at")] == [2, 18, NOON + 3620]
    assert {i: p["body_state"] for i, p in first.items() if p["body_state"] != "readable_text"} == {
        "NOTE-EMPTY-VALID": "empty_body", "NOTE-LOCKED": "locked_encrypted", "NOTE-MISSING-DATA": "missing_notedata", "NOTE-CORRUPT-ZDATA": "corrupt_decode_error",
        "NOTE-ZERO-LEN-ZDATA": "corrupt_decode_error", "NOTE-EMPTY-GZIP-ZDATA": "unreadable_structure", "NOTE-UNREADABLE-NO-DOC": "unreadable_structure"}

    # a whole earlier session was deleted: its length is known, its text is not and never will be
    (_, rewritten), = versions(ledger, "NOTE-ALL-DELETED-SESSION")
    assert (rewritten["tombstone_deleted_chars"], rewritten["deleted_text_recoverable"]) == (24, False)
    # empty, locked and unreadable are three things
    states = {i: versions(ledger, i)[0][1] for i in raw}
    assert {i for i, p in states.items() if p["body"] == ""} == {"NOTE-EMPTY-VALID"}
    assert (states["NOTE-LOCKED"]["body"], states["NOTE-LOCKED"]["body_state"]) == (None, "locked_encrypted")
    assert s.mark["stuck"].keys() == UNREADABLE and not any("body" in s.mark["notes"][i][2] for i in UNREADABLE)
    # no attachment file left, and the bookmark holds no content
    assert ledger.sent == 0 and not any(word in json.dumps(ledger.cursors) for word in ("Shared Architecture", "Rewritten", "Ideas"))
    assert s.scan() == counts(stuck=5)


# ───────────── identity and versions ─────────────

def test_two_notes_with_one_title_stay_two(ledger, store):
    one, two = store.note(10, "Shopping", "milk"), store.note(11, "Shopping", "milk")
    assert store.start() == counts(new=2) and texts(ledger, one) == texts(ledger, two) == ["milk"]
    store.write(11, "bread")
    assert store.scan() == counts(new=1) and (texts(ledger, one), texts(ledger, two)) == (["milk"], ["milk", "bread"])


def test_a_move_and_a_renamed_folder_are_versions_of_the_same_note(ledger, store):
    note = store.note(10, "Trip", "pack")
    store.start()
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 4 WHERE Z_PK = 10")                 # the modification time is still the old one
    assert store.scan() == counts(new=1)
    store.sql(f"UPDATE {OBJ} SET ZTITLE2 = 'Travel' WHERE Z_PK = 4")
    assert store.scan() == counts(new=1)
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 9999 WHERE Z_PK = 10")              # it names a folder that is not there: this is not "no folder"
    assert store.scan() == counts(stuck=1) and store.mark["stuck"] == {note: f"its link to the folder does not resolve (since {DAY})"}
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 4 WHERE Z_PK = 10")
    assert store.scan() == counts()
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = NULL WHERE Z_PK = 10")              # in no folder: said as such, not kept in the last one
    assert store.scan() == counts(new=1)
    seen = [p for _, p in versions(ledger, note)]
    assert [(p["folder_id"], p["folder_title"]) for p in seen] == [("FOLDER-1", "Ideas"), ("FOLDER-2", "Plans"), ("FOLDER-2", "Travel"), (None, None)]
    assert {p["body"] for p in seen} == {"pack"} and len({p["modified_apple"] for p in seen}) == 1


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("value, why", [
    *((value, "its folder has no usable ZIDENTIFIER") for value in ("NULL", "''", "' '", "'FOLDER' || char(0)", "x'464f4c444552'")),
    ("'FOLDER-1'", "the ZIDENTIFIER of its folder is not unique")])
def test_a_move_between_folders_that_cannot_be_told_apart_is_named(ledger, store, value, why, known):
    """Both have one title too, so a record would look the same wherever the note is."""
    note, free = store.note(10, "Trip", "pack"), store.note(11, "Loose", "A", ZFOLDER=None)
    store.sql(f"UPDATE {OBJ} SET ZTITLE2 = 'Same' WHERE Z_PK IN (3, 4)")
    if known:
        assert store.start() == counts(new=2)
    before = versions(ledger, note)
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = {value} WHERE Z_PK IN (3, 4)")
    for n, folder in enumerate((3, 4, 3, 4)):
        store.sql(f"UPDATE {OBJ} SET ZFOLDER = {folder} WHERE Z_PK = 10")
        store.write(11, f"text {n}")                                            # a note in no folder goes on
        assert (store.scan() if known or n else store.start()) == counts(new=1, stuck=1)
        assert store.mark["stuck"] == {note: f"{why} (since {DAY})"} and versions(ledger, note) == before
    assert texts(ledger, free)[-4:] == [f"text {n}" for n in range(4)]
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'FOLDER-' || (Z_PK - 2) WHERE Z_PK IN (3, 4)")
    assert store.scan() == counts(new=1) and store.scan() == counts()
    assert [p["folder_id"] for _, p in versions(ledger, note)] == ["FOLDER-1"] * known + ["FOLDER-2"]


def test_folders_of_two_accounts_may_have_the_same_id(ledger, store):
    """Only the notes in a folder show whose it is."""
    note, theirs = store.note(10, "Trip", "pack"), store.note(20, "Private", "theirs", account=2, ZFOLDER=5)
    store.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE2, ZFOLDERTYPE) VALUES (5, 15, 'FOLDER-1', 'Their folder', 0)")
    assert store.start() == counts(new=1) and store.scan() == counts()
    for change in ("ZFOLDER = 4 WHERE Z_PK = 10", "ZFOLDER = 3 WHERE Z_PK = 10", "ZTITLE2 = 'Travel' WHERE Z_PK = 3"):
        store.sql(f"UPDATE {OBJ} SET {change}")
        assert store.scan() == counts(new=1)
    assert [(p["folder_id"], p["folder_title"]) for _, p in versions(ledger, note)] == [
        ("FOLDER-1", "Ideas"), ("FOLDER-2", "Plans"), ("FOLDER-1", "Ideas"), ("FOLDER-1", "Travel")]
    store.write(10, "later")
    for change, back in (("NULL WHERE Z_PK = 20", "5 WHERE Z_PK = 20"),         # now nothing shows that the other folder is not this account's
                         ("5 WHERE Z_PK = 10", "3 WHERE Z_PK = 10")):           # the note itself is there
        store.sql(f"UPDATE {OBJ} SET ZFOLDER = {change}")
        assert store.scan() == counts(stuck=1) and store.mark["stuck"] == {note: f"the ZIDENTIFIER of its folder is not unique (since {DAY})"}
        store.sql(f"UPDATE {OBJ} SET ZFOLDER = {back}")
    assert store.scan() == counts(new=1) and texts(ledger, note)[-1] == "later"
    assert not any(word in held(ledger) + json.dumps(ledger.cursors) for word in (theirs, "Their folder", "theirs"))


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("account", [2, None, 999], ids=["another account", "no account", "no such account"])
def test_a_mixed_folder_does_not_tell_two_with_one_id_apart(ledger, store, account, known):
    """Folder 5 differs from folder 3 only in its row. Which notes are in them cannot say whose they are once one has notes of two."""
    note, free = store.note(10, "Trip", "pack"), store.note(11, "Loose", "A", ZFOLDER=4)
    store.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE2, ZFOLDERTYPE) VALUES (5, 15, 'FOLDER-1', 'Ideas', 0)")
    store.note(20, "Private", "theirs", account=2, ZFOLDER=5)
    if known:
        assert store.start() == counts(new=2)                                   # each folder has notes of one account
    before = versions(ledger, note)
    store.note(21, "Private", "theirs", account=account, ZFOLDER=3)
    for n, folder in enumerate((3, 5, 3)):
        store.sql(f"UPDATE {OBJ} SET ZFOLDER = {folder} WHERE Z_PK = 10")
        store.write(11, f"text {n}")                                            # its folder is the only one with that id: it goes on
        assert (store.scan() if known or n else store.start()) == counts(new=1, stuck=1)
        assert store.mark["stuck"] == {note: f"the ZIDENTIFIER of its folder is not unique (since {DAY})"} and versions(ledger, note) == before
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 4 WHERE Z_PK = 21")
    assert store.scan() == counts(new=0 if known else 1) and store.scan() == counts()
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 4 WHERE Z_PK = 10")                 # 4 is mixed now, but no other folder has its id
    assert store.scan() == counts(new=1) and [p["folder_id"] for _, p in versions(ledger, note)] == ["FOLDER-1", "FOLDER-2"]
    assert texts(ledger, free)[-3:] == [f"text {n}" for n in range(3)] and "Private" not in held(ledger)


def test_folder_ids_that_only_the_column_calls_equal_are_two(ledger, store):
    note = store.note(10, "Trip", "pack")
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'folder-1' WHERE Z_PK = 4")
    compare_ids_by(store, "NOCASE")
    assert store.start() == counts(new=1)
    store.sql(f"UPDATE {OBJ} SET ZFOLDER = 4 WHERE Z_PK = 10")
    assert store.scan() == counts(new=1) and [p["folder_id"] for _, p in versions(ledger, note)] == ["FOLDER-1", "folder-1"]


def test_a_return_to_an_earlier_text_is_a_third_version(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    first = store.mark["scan_ms"]
    store.write(10, "B")
    store.scan()
    store.write(10, "A")                                                        # exactly the first content, also the modification time
    assert store.scan() == counts(new=1)
    assert [(t, p["body"]) for t, p in versions(ledger, note)] == [(first, "A"), (first + 1000, "B"), (first + 2000, "A")]


def test_scanning_again_adds_nothing(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    assert [store.scan() for _ in range(2)] == [counts(), counts()] and len(versions(ledger, note)) == 1
    last = store.mark["scan_ms"]
    store.write(10, "B")
    assert store.scan(now_ms=SCAN - 10**9) == counts(new=1)                     # the clock was set back: still after the last scan
    assert [t for t, _ in versions(ledger, note)] == [SCAN + 2000, last + 1] and texts(ledger, note) == ["A", "B"]


def test_three_times_are_kept_apart(ledger, store):
    note = store.note(10, "Dentist", "On 2019-05-06 at 09:30, see the letter of 2031-01-01")
    store.start()
    (observed, p), = versions(ledger, note)
    (said, _), = ledger.rows.popitem()[1]
    assert observed == SCAN + 2000 and p["modified_apple"] == unix_to_apple(NOON + 10) and p["last_written_at"] == NOON and p["time_source"] == "modified_apple"
    assert store.mark["notes"][note][1] == (NOON + 10) * 1000 and not {"2019", "2031"} & {str(said.t.year)}


# ───────────── interruption ─────────────

class Breaks(Client):
    """The connection breaks at the given batch, before or after the ledger took it."""

    def __init__(self, ledger: Ledger, at: int, taken: bool) -> None:
        super().__init__(token="device-a", http=ledger.client().http)
        self.at, self.taken = at, taken

    def put_batch(self, jsonl: bytes, compress: bool = True) -> dict:
        self.at -= 1
        if self.at == 0:
            if self.taken:
                super().put_batch(jsonl, compress)
            raise httpx.ReadError("no answer")
        return super().put_batch(jsonl, compress)


@pytest.mark.parametrize("taken", [False, True], ids=["before it was stored", "after it was stored"])
@pytest.mark.parametrize("at", [1, 2, 3])
def test_an_interrupted_save_is_continued_without_a_gap_or_a_second_copy(ledger, store, at, taken):
    notes = [store.note(pk, f"Note {pk}", f"text {pk}") for pk in (10, 11, 12)]
    store.start()
    for pk in (10, 11, 12):
        store.write(pk, f"new {pk}")
    with pytest.raises(httpx.ReadError):
        store.scan(client=Breaks(ledger, at, taken), page=1)
    done = at if taken else at - 1
    assert sum(len(versions(ledger, n)) == 2 for n in notes) == done
    assert store.scan() == counts(new=3 - done) and store.scan() == counts()
    assert [texts(ledger, n) for n in notes] == [[f"text {pk}", f"new {pk}"] for pk in (10, 11, 12)]


def test_a_rolled_back_transaction_moves_nothing(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    ledger.fails = True
    assert waits(store, "500", UploadError).status == 500
    ledger.fails = False
    assert store.scan() == counts(new=1) and texts(ledger, note) == ["A", "B"]


def test_another_writer_stops_this_one(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    ledger.before_put = store.scan                                              # another run of the same collector is faster
    with pytest.raises(Pending, match="别的进程"):
        store.scan()
    assert texts(ledger, note) == ["A", "B"] and store.scan() == counts()


class Overtaken(Client):
    """Something happens right before this run asks for the bookmark for the given time. The first time is before the store is copied, all others are after it."""

    def __init__(self, ledger: Ledger, at: int, meanwhile) -> None:
        super().__init__(token="device-a", http=ledger.client().http)
        self.at, self.meanwhile = at, meanwhile

    def exchange(self, sources: list[str]) -> dict:
        self.at -= 1
        if self.at == 0:
            self.meanwhile()
        return super().exchange(sources)


AFTER_THE_COPY = pytest.mark.parametrize("at", [2, 3], ids=["before the stream is opened", "before the batch"])


@AFTER_THE_COPY
def test_a_copy_that_another_run_overtook_is_not_a_newer_version(ledger, store, at):
    """The copy says A. While it was made, another run delivered B. Sent now, A would count as what came after B."""
    note = store.note(10, "Plan", "A")
    store.start()

    def meanwhile() -> None:
        store.write(10, "B")
        assert store.scan() == counts(new=1)
    with pytest.raises(Pending, match="别的进程"):
        store.scan(client=Overtaken(ledger, at, meanwhile))
    assert [store.scan() for _ in range(2)] == [counts(), counts()] and texts(ledger, note) == ["A", "B"]
    store.write(10, "A")                                                        # a return that really happened is still seen
    assert store.scan() == counts(new=1) and texts(ledger, note) == ["A", "B", "A"]


@AFTER_THE_COPY
def test_a_note_that_only_the_other_run_could_see_is_not_lost(ledger, store, at):
    """It is newer than the copy, has no time and waits in `stuck`. That the copy does not have it says nothing."""
    store.note(10, "Plan", "A")
    store.start()

    def meanwhile() -> None:
        store.note(11, "New", "x", ZCREATIONDATE3=None, ZMODIFICATIONDATE1=None)
        assert store.scan() == counts(stuck=1)
    with pytest.raises(Pending, match="别的进程"):
        store.scan(client=Overtaken(ledger, at, meanwhile))
    assert store.scan() == counts(stuck=1) and "lost" not in store.mark
    store.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 11")                             # now it is gone, and counted once
    assert [store.scan() for _ in range(2)] == [counts(lost=1)] * 2


@AFTER_THE_COPY
def test_a_failed_copy_says_nothing_about_a_store_that_another_run_read(ledger, store, tmp_path, at):
    note = store.note(10, "Plan", "A")
    store.start()

    def meanwhile() -> None:
        store.write(10, "B")
        assert store.scan() == counts(new=1)
    with pytest.raises(Pending, match="别的进程"):
        store.scan(client=Overtaken(ledger, at, meanwhile), path=tmp_path / "nowhere" / "NoteStore.sqlite")
    assert "down" not in store.mark and store.scan() == counts() and texts(ledger, note) == ["A", "B"]


def test_a_run_that_ended_before_the_first_question_overtakes_nothing(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()

    def meanwhile() -> None:
        store.write(10, "B")
        assert store.scan() == counts(new=1)
        store.write(10, "C")
    assert store.scan(client=Overtaken(ledger, 1, meanwhile)) == counts(new=1) and texts(ledger, note) == ["A", "B", "C"]


@AFTER_THE_COPY
def test_another_stream_of_the_source_does_not_stop_this_one(ledger, store, at):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    other = lambda: ledger.client().upload([], cursors={SOURCE: {**ledger.cursors[SOURCE], "other": {"id": 1}}})
    assert store.scan(client=Overtaken(ledger, at, other)) == counts(new=1)
    assert texts(ledger, note) == ["A", "B"] and ledger.cursors[SOURCE]["other"] == {"id": 1}


# ───────────── another library, an identity that is not known ─────────────

def test_a_new_library_starts_over_and_overwrites_nothing(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", B)
    store.write(10, "from the new library")
    assert store.scan() == counts(new=1)
    assert (texts(ledger, note), texts(ledger, note, library=B)) == (["A"], ["from the new library"])

    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", A)                            # a backup was restored: only the owner can say so
    store.write(10, "A")
    ask = waits(store, "以前用过的库").ask
    assert ask[2] == "library"
    ledger.confirm(*ask)
    before = max(t for t, _ in versions(ledger, note))
    assert store.scan(now_ms=0) == counts(same=1) and store.mark["scan_ms"] > before
    assert (texts(ledger, note), texts(ledger, note, library=B)) == (["A"], ["from the new library"])


@pytest.mark.parametrize("change", ["DROP TABLE Z_METADATA", "DELETE FROM Z_METADATA", "UPDATE Z_METADATA SET Z_UUID = ' '", "UPDATE Z_METADATA SET Z_UUID = x'4142'",
                                    f"INSERT INTO Z_METADATA (Z_UUID) VALUES ('{B}')"], ids=["no table", "no row", "blank", "not text", "two marks"])
def test_an_unknown_library_waits(ledger, store, change):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    store.sql(change)
    assert waits(store, "哪一个库").ask is None
    assert any("哪一个库" in line for line in query.bookmark(ledger.cursors[SOURCE])[0]) and texts(ledger, note) == ["A"]


@pytest.mark.parametrize("change", ["ZIDENTIFIER = 'RENUMBERED' WHERE Z_PK = 1", f"ZIDENTIFIER = '{ACCOUNT}' WHERE Z_PK = 2"], ids=["not there", "twice"])
def test_an_unknown_account_waits(ledger, store, change):
    store.note(10, "Plan", "A")
    store.start()
    store.sql(f"UPDATE {OBJ} SET {change}")
    assert waits(store, "哪个账户").ask is None


@pytest.mark.parametrize("collation, alike", [("BINARY", ACCOUNT.lower()), ("NOCASE", ACCOUNT.lower()), ("RTRIM", f"{ACCOUNT} ")])
def test_an_account_that_the_column_calls_equal_is_another_one(ledger, store, collation, alike):
    """Both accounts have a note with the same id. The text of the other one must not become a version of this one."""
    compare_ids_by(store, collation)
    note = store.note(10, "Plan", "mine")
    store.note(20, "Their plan", "theirs", account=2, ZIDENTIFIER=note)
    assert store.start() == counts(new=1)
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'INACTIVE' WHERE Z_PK = 1")
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = 2", alike)
    assert [waits(store, "哪个账户").ask for _ in range(2)] == [None, None]
    assert texts(ledger, note) == ["mine"] and "heir" not in held(ledger) + json.dumps(ledger.cursors)

    store.write(10, "still mine")
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = 1", ACCOUNT)         # the other one keeps its id: two accounts, and no doubt which is which
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()] and texts(ledger, note) == ["mine", "still mine"]
    assert store.start(source=OTHER, account_id=alike) == counts(new=1) and texts(ledger, note, source=OTHER) == ["theirs"]
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = 2", ACCOUNT)         # now it is the same id twice
    assert waits(store, "哪个账户").ask is None


@pytest.mark.parametrize("value", ["", " ", "\t\n", "ACCOUNT\0"])
def test_an_account_id_that_names_nothing_waits_although_the_store_has_it(ledger, store, value):
    store.note(10, "Plan", "A")
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = 1", value)
    assert waits(store, "哪个账户", account_id=value).ask is None and ledger.cursors == {}
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = 1", ACCOUNT)
    assert store.start() == counts(new=1)


@pytest.mark.parametrize("value", ["NULL", "'NOTE-10'"], ids=["none", "used twice"])
def test_a_note_without_an_id_of_its_own_stops_the_scan(ledger, store, value):
    store.note(10, "Plan", "A"), store.note(11, "Plan", "B")
    store.start()
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = {value} WHERE Z_PK = 11")
    waits(store, "ZIDENTIFIER", NotNow)
    assert "ZIDENTIFIER" in store.mark["down"]["why"]


def test_a_store_that_cannot_be_read_is_not_an_empty_one(ledger, store, tmp_path):
    note = store.note(10, "Plan", "A")
    store.start()
    waits(store, "哪一个库", path=tmp_path / "nowhere" / "NoteStore.sqlite")
    assert store.mark["down"]["day"] == DAY and "FileNotFoundError" in store.mark["down"]["why"]
    store.sql(f"ALTER TABLE {OBJ} RENAME COLUMN ZTITLE1 TO ZTITLE9")            # another version of the app
    waits(store, "ZTITLE1", NotNow)
    store.sql(f"ALTER TABLE {OBJ} RENAME COLUMN ZTITLE9 TO ZTITLE1")
    assert store.scan() == counts() and "down" not in store.mark and texts(ledger, note) == ["A"]


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@pytest.mark.parametrize("mode", ["wal", "journal"])
@pytest.mark.parametrize("link", ALIASES)
def test_a_store_under_another_name_is_not_read(ledger, store, tmp_path, link, mode, known):
    """The file alone says that nothing changed, or shows a change that is undone later. Neither may become history."""
    note, other = store.note(10, "Plan", "A"), store.note(11, "List", "B")
    if known:
        assert store.start() == counts(new=2)
    else:
        ledger.confirm(*waits(store, "没有收过").ask)
    alias = tmp_path / "elsewhere" / "NoteStore.sqlite"
    alias.parent.mkdir()
    with half_written(store.path, mode, f"UPDATE {OBJ} SET ZTITLE1 = 'Changed' WHERE Z_PK = 10", "DELETE FROM ZICNOTEDATA WHERE ZNOTE = 11",
                      f"DELETE FROM {OBJ} WHERE Z_PK = 11", "SELECT count(*) FROM Z_METADATA"):
        assert alone(store.path, f"SELECT ZTITLE1 FROM {OBJ} WHERE Z_ENT = 12") == (["Plan", "List"] if mode == "wal" else ["Changed"])
        ALIASES[link](store.path, alias)
        for _ in range(2):
            assert waits(store, REFUSED, path=alias).ask is None
            assert not known or REFUSED in store.mark["down"]["why"] and str(tmp_path) not in store.mark["down"]["why"]
        alias.unlink()
        assert store.scan() == (counts(new=1, missing=int(known)) if mode == "wal" else counts(new=0 if known else 2))
    assert store.scan() == counts(missing=int(known and mode == "wal")) and not {"down", "lost"} & store.mark.keys() and store.mark["stuck"] == {}
    titles = {i: [p["title"] for _, p in versions(ledger, i)] for i in (note, other)}
    assert titles == ({note: ["Plan"] * known + ["Changed"], other: ["List"] * known} if mode == "wal" else {note: ["Plan"], other: ["List"]})


# ───────────── the library was recognized, and then the store cannot be read ─────────────

BROKEN = pytest.mark.parametrize("breaks, repairs, why", [
    ("ALTER TABLE ZICNOTEDATA RENAME COLUMN ZDATA TO ZDATA9", "ALTER TABLE ZICNOTEDATA RENAME COLUMN ZDATA9 TO ZDATA", "ZICNOTEDATA has no ZDATA"),
    ("INSERT INTO Z_PRIMARYKEY (Z_ENT, Z_NAME) VALUES (52, 'ICNote')", "DELETE FROM Z_PRIMARYKEY WHERE Z_ENT = 52", "one number of its own to ICNote"),
    (f"UPDATE {OBJ} SET ZIDENTIFIER = 'NOTE-10' WHERE Z_PK = 11", f"UPDATE {OBJ} SET ZIDENTIFIER = 'NOTE-11' WHERE Z_PK = 11", "same ZIDENTIFIER"),
], ids=["another schema", "two numbers for notes", "one id twice"])
NO_TIME = {"ZCREATIONDATE3": None, "ZMODIFICATIONDATE1": None}


def dated(store: Store, pk: int) -> None:
    store.sql(f"UPDATE {OBJ} SET ZCREATIONDATE3 = ?, ZMODIFICATIONDATE1 = ? WHERE Z_PK = ?", unix_to_apple(NOON), unix_to_apple(NOON + pk), pk)


@BROKEN
@pytest.mark.parametrize("library", [A, B], ids=["same library", "another library"])
def test_a_store_that_cannot_be_read_takes_over_no_library(ledger, store, library, breaks, repairs, why):
    """One note is delivered and one waits. If the failed scan counted, the one that waits would be lost, and the owner would be asked about the first library."""
    note, waiting = store.note(10, "Plan", "A"), store.note(11, "New", "x", **NO_TIME)
    assert store.start() == counts(new=1, stuck=1)
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", library)
    store.sql(breaks)
    for _ in range(2):
        assert waits(store, why).ask is None and why in store.mark["down"]["why"]
        assert any(why in line for line in query.bookmark(ledger.cursors[SOURCE])[0])           # /v1/status shows it
    store.sql(repairs)
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", A)
    dated(store, 11)
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()] and not {"down", "lost"} & store.mark.keys() and store.mark["past"] == {}
    assert (texts(ledger, note), texts(ledger, waiting)) == (["A"], ["x"])


@BROKEN
def test_a_library_that_was_read_counts_although_its_notes_wait(ledger, store, breaks, repairs, why):
    """The control: not one note of the new library can be sent, but all of it was read. What waited in the first one cannot be read any more."""
    note, waiting = store.note(10, "Plan", "A"), store.note(11, "New", "x", **NO_TIME)
    store.start()
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", B)
    store.sql(f"UPDATE {OBJ} SET ZCREATIONDATE3 = NULL, ZMODIFICATIONDATE1 = NULL WHERE Z_PK = 10")
    store.sql(breaks)
    waits(store, why)
    store.sql(repairs)
    assert store.scan() == counts(stuck=2, lost=1) and store.mark["stuck"].keys() == {note, waiting} and "down" not in store.mark
    assert [p["notes"].keys() for p in store.mark["past"].values()] == [{note}] and store.mark["lost"]["last"] == waiting
    dated(store, 10), dated(store, 11)
    assert store.scan() == counts(new=2, lost=1) and [texts(ledger, i, library=B) for i in (note, waiting)] == [["A"], ["x"]]
    assert texts(ledger, note) == ["A"] and store.scan() == counts(lost=1)


@BROKEN
def test_a_first_scan_that_cannot_be_read_leaves_no_library_behind(ledger, store, breaks, repairs, why):
    note, _ = store.note(10, "Plan", "A"), store.note(11, "New", "x")
    ledger.confirm(*waits(store, "没有收过").ask)
    store.sql(breaks)
    waits(store, why)
    assert store.mark.keys() == {"confirmed_by_owner"}
    store.sql(repairs)
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", B)
    assert waits(store, "没有收过").ask[2] == "new-source"                     # the answer was about the first library
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", A)
    assert store.scan() == counts(new=2) and texts(ledger, note) == ["A"] and store.mark["past"] == {}


# ───────────── rows that cannot be joined ─────────────

# What makes two rows one, or a row none, once nothing in the table prevents it: (the order of the rows, the change). Row 11 is a note of another account
NO_KEY = pytest.mark.parametrize("order, change", [
    ("Z_PK", "Z_PK = 10 WHERE Z_PK = 11"), ("Z_PK DESC", "Z_PK = 10 WHERE Z_PK = 11"),
    *(("Z_PK", f"Z_PK = {value} WHERE Z_PK = 10") for value in ("NULL", "'10'", "10.0")),
], ids=["used twice", "used twice, other order", "none", "text", "not an integer"])
# Every column that names a row or a kind of row
LINKS = [*((OBJ, name) for name in ("Z_ENT", "ZACCOUNT7", "ZFOLDER", "ZNOTE", "ZACCOUNT1", "ZMEDIA")), ("ZICNOTEDATA", "ZNOTE")]


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@NO_KEY
def test_a_row_without_a_key_of_its_own_stops_the_scan(ledger, store, tmp_path, order, change, known):
    """Joined by the key of row 10, row 11 would be read as this account's, and its id would stay in the bookmark after the store is right again."""
    note, theirs, waiting = store.note(10, "Plan", "A"), store.note(11, "Private", "theirs", account=2), store.note(12, "New", "x", **NO_TIME)
    if known:
        assert store.start() == counts(new=1, stuck=1)
        store.write(10, "B")
    else:
        ledger.confirm(*waits(store, "没有收过").ask)
    good = shutil.copy(store.path, tmp_path / "good")
    redeclare(store, order=order, Z_PK="")
    store.sql(f"UPDATE {OBJ} SET {change}")
    for _ in range(2):
        assert waits(store, "Z_PK of its own", NotNow).ask is None
        assert theirs not in json.dumps(ledger.cursors) and ("Z_PK of its own" in store.mark["down"]["why"] if known else "down" not in store.mark)
    shutil.copy(good, store.path)
    assert [store.scan() for _ in range(2)] == [counts(new=1, stuck=1), counts(stuck=1)] and "down" not in store.mark
    assert texts(ledger, note) == (["A", "B"] if known else ["A"])
    assert store.mark["stuck"] == {waiting: f"no usable time (since {DAY})"} and "heirs" not in held(ledger) and theirs not in json.dumps(ledger.cursors)


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@pytest.mark.parametrize("table, link, kind", [*((*link, "TEXT") for link in LINKS), (OBJ, "ZNOTE", "")])
def test_a_link_that_is_not_declared_as_an_integer_stops_the_scan(ledger, primary, tmp_path, table, link, kind, known):
    """SQL finds row 10 for the text '10' too, but what it returns is not the key of that row."""
    if known:
        assert primary.start() == counts(new=15, stuck=5)
        primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    else:
        ledger.confirm(*waits(primary, "没有收过").ask)
    good = shutil.copy(primary.path, tmp_path / "good")
    redeclare(primary, table, **{"Z_PK": "INTEGER PRIMARY KEY", link: kind})
    for _ in range(2):
        assert waits(primary, f"{table} does not declare {link} as an integer$", NotNow).ask is None
    shutil.copy(good, primary.path)
    assert [primary.scan() for _ in range(2)] == [counts(new=1 if known else 15, stuck=5), counts(stuck=5)] and "down" not in primary.mark


@pytest.mark.parametrize("order", ["Z_PK", "Z_PK DESC"])
def test_a_table_in_which_every_row_has_its_key_is_read_whatever_it_declares(ledger, primary, order):
    """The control: what counts is that the rows can be joined, not how the table came to be."""
    assert primary.start() == counts(new=15, stuck=5)
    before = held(ledger)
    redeclare(primary, order=order, Z_PK="INT", ZNOTE="BIGINT")
    assert primary.scan() == counts(stuck=5) and held(ledger) == before
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert [primary.scan() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)]


@pytest.mark.parametrize("at", [2, 3, 4], ids=["before the stream is opened", "before the failure is reported", "before it is written"])
def test_a_copy_that_cannot_be_read_says_nothing_about_a_store_that_another_run_read(ledger, store, at):
    note = store.note(10, "Plan", "A")
    store.start()
    store.sql("UPDATE Z_METADATA SET Z_UUID = ?", B)
    store.sql("ALTER TABLE ZICNOTEDATA RENAME COLUMN ZDATA TO ZDATA9")
    after = []

    def meanwhile() -> None:
        store.sql("ALTER TABLE ZICNOTEDATA RENAME COLUMN ZDATA9 TO ZDATA")
        store.sql("UPDATE Z_METADATA SET Z_UUID = ?", A)
        store.write(10, "B")
        assert store.scan() == counts(new=1)
        after.append(json.dumps(ledger.cursors))
    with pytest.raises(Pending, match="别的进程") as e:
        store.scan(client=Overtaken(ledger, at, meanwhile))
    assert e.value.ask is None and [json.dumps(ledger.cursors)] == after and store.scan() == counts() and texts(ledger, note) == ["A", "B"]


# ───────────── locked, corrupt, missing ─────────────

def test_a_text_that_cannot_be_read_does_not_replace_the_known_one(ledger, store):
    note, other = store.note(10, "Plan", "A"), store.note(11, "Other", "x")
    store.start()
    store.write(10, b"\x00\xff")
    store.write(11, "y")
    assert store.scan() == counts(new=1, stuck=1) and (texts(ledger, note), texts(ledger, other)) == (["A"], ["x", "y"])
    assert store.mark["stuck"][note].startswith("body: corrupt_decode_error")
    store.write(10, "B")
    assert store.scan() == counts(new=1) and texts(ledger, note) == ["A", "B"] and store.mark["stuck"] == {}


def test_a_corrupt_note_that_was_never_readable_says_so_and_is_repaired(ledger, store):
    note = store.note(10, "Plan", "")
    store.write(10, b"\x00\xff")
    assert store.start() == counts(new=1, stuck=1)
    store.write(10, "at last")
    assert store.scan() == counts(new=1)
    assert [(p["body"], p["body_state"]) for _, p in versions(ledger, note)] == [(None, "corrupt_decode_error"), ("at last", "readable_text")]


def test_a_note_that_is_locked_later_keeps_its_earlier_text_as_a_version(ledger, store):
    note = store.note(10, "Diary", "before the lock")
    store.start()
    store.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = 1 WHERE Z_PK = 10")
    store.write(10, b"ciphertext")
    assert store.scan() == counts(new=1)
    assert [(p["body"], p["body_state"], p["locked"]) for _, p in versions(ledger, note)] == [
        ("before the lock", "readable_text", False), (None, "locked_encrypted", True)]


def test_a_missing_note_is_named_and_not_called_deleted(ledger, store):
    """What it means is #53. Until then the ledger keeps the note, and the bookmark says since when it was not listed."""
    note, broken = store.note(10, "Plan", "A"), store.note(11, "Broken", "")
    store.sql(f"UPDATE {OBJ} SET ZCREATIONDATE3 = NULL, ZMODIFICATIONDATE1 = NULL WHERE Z_PK = 11")        # no time: never delivered
    assert store.start() == counts(new=1, stuck=1)
    store.sql(f"UPDATE {OBJ} SET Z_PK = Z_PK + 100, ZACCOUNT7 = 2, ZIDENTIFIER = 'ELSEWHERE-' || Z_PK WHERE Z_PK IN (10, 11)")
    assert store.scan() == counts(lost=1, missing=1)
    since = store.mark["missing"]
    assert since == {note: store.mark["scan_ms"]} and store.mark["lost"]["last"] == broken
    assert store.scan() == counts(lost=1, missing=1) and store.mark["missing"] == since and texts(ledger, note) == ["A"]
    store.sql(f"UPDATE {OBJ} SET Z_PK = 10, ZACCOUNT7 = 1, ZIDENTIFIER = 'NOTE-10' WHERE Z_PK = 110")
    assert store.scan() == counts(lost=1) and store.mark["missing"] == {} and texts(ledger, note) == ["A"]


# ───────────── what `stuck` and `lost` say (collectors/delivery.py) ─────────────

@pytest.mark.parametrize("taken", [False, True], ids=["before it was stored", "after it was stored"])
@pytest.mark.parametrize("earlier, said", [
    ({}, {"unproven": 0}), ({"n": 3}, {}), ({"n": 0, "unknown": True}, {"unknown": True}),
    ({"n": 3, "unproven": 2, "unknown": True}, {"unproven": 2, "unknown": True}),
], ids=["no loss", "a count", "unknown", "unknown and unproven"])
def test_a_later_loss_does_not_make_an_earlier_one_certain(ledger, store, earlier, said, taken):
    """`unknown`: `n` is only what was seen, as a library switch may leave it (#30). Written by hand here, nothing in this tree sets it."""
    never_sent = [store.note(pk, "Broken", "x", ZCREATIONDATE3=None, ZMODIFICATIONDATE1=None) for pk in (11, 12)]
    assert store.start() == counts(stuck=2)
    if earlier:
        store.mark["lost"] = {"last": 0, "why": "another library", "day": "2026-12-08", **earlier}
    for n, note in enumerate(never_sent, 1):
        store.sql(f"DELETE FROM {OBJ} WHERE ZIDENTIFIER = ?", note)
        with pytest.raises(httpx.ReadError):
            store.scan(client=Breaks(ledger, 1, taken))
        total = earlier.get("n", 0) + n                                         # counted once, whether or not the answer arrived
        assert store.scan() == counts(stuck=2 - n, lost=total)
        assert store.mark["lost"] == {"n": total, "last": note, "why": f"no usable time (since {DAY})", "day": DAY, **said}


def test_a_gap_in_the_ids_adds_to_the_upper_bound_and_ends_no_doubt():
    """How #41 counts ids without a row. The state that was given stays as it is, because a batch that is sent again starts from it."""
    state = {"id": 7, "stuck": {}, "lost": {"n": 4, "last": 5, "why": "purged", "day": DAY, "unproven": 3, "unknown": True}}
    before = json.dumps(state)
    assert lose(state, 2, 9, "a gap", NEXT_DAY, unproven=2) == {
        "id": 7, "stuck": {}, "lost": {"n": 6, "last": 9, "why": "a gap", "day": NEXT_DAY, "unproven": 5, "unknown": True}}
    assert json.dumps(state) == before


def test_a_note_that_is_lost_is_counted_with_its_last_reason(ledger, store):
    note = store.note(10, "Plan", "A", ZCREATIONDATE3=None, ZMODIFICATIONDATE1=None)
    store.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'a' || char(0) || 'b' WHERE Z_PK = 10")
    assert store.start() == counts(stuck=1) and store.mark["stuck"] == {note: f"no usable time (since {DAY})"}
    store.sql(f"UPDATE {OBJ} SET ZMODIFICATIONDATE1 = ? WHERE Z_PK = 10", unix_to_apple(NOON))
    assert store.scan(today=NEXT_DAY) == counts(stuck=1)
    store.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")
    assert store.scan(today="2026-12-11") == counts(lost=1) and store.mark["stuck"] == {}
    assert (store.mark["lost"]["why"], store.mark["lost"]["day"]) == (f"title: text that cannot be stored unchanged (since {NEXT_DAY})", "2026-12-11")


def test_a_reason_is_that_of_the_last_try_and_has_the_day_it_began():
    """Through a batch that is halved, a refusal and the retry after it. What another run or page set aside is not touched."""
    refuses, saved = {"b": "too odd"}, []

    def save(records: list[dict], state: dict, files: dict) -> dict:
        if len(records) > 2:
            raise UploadError(413, {})
        if bad := [{"line": n, "error": refuses[r["ext_id"]]} for n, r in enumerate(records, 2) if r["ext_id"] in refuses]:
            raise UploadError(422, {"bad": bad})
        saved.append(state)
        return {"new": len(records), "same": 0, "refused": 0}

    def run(stuck: dict, today: str, *items: Item) -> dict:
        deliver(save, {"stuck": stuck}, list(items), lambda state, _items, _sent: state, today)
        return saved[-1]["stuck"]

    a, b, c = (Item(key, {"ext_id": key, "payload": {}}, why) for key, why in (("a", None), ("b", "half read"), ("c", None)))
    d = Item("d", None, "no usable time")
    old = {"a": "too odd (since 2026-12-08)", "b": "too odd (since 2026-12-08)", "z": "elsewhere (since 2026-12-08)"}
    first = run(old, DAY, a, b, c, d)
    assert saved[0]["stuck"] == {"b": old["b"], "z": old["z"]} and first == {"b": old["b"], "z": old["z"], "d": f"no usable time (since {DAY})"}
    refuses.clear()                                                             # b is accepted now, and says itself what is unknown
    second = run(first, NEXT_DAY, b, d)
    assert second == {**first, "b": f"half read (since {NEXT_DAY})"}
    assert run(second, "2026-12-11", b._replace(why=None), d._replace(record=c.record, why=None)) == {"z": old["z"]}


# ───────────── accounts and permission ─────────────

def test_two_accounts_of_one_store_and_only_one_is_allowed(ledger, store):
    mine, theirs = store.note(10, "Plan", "mine"), store.note(20, "Plan", "theirs", account=2)
    store.start()
    assert "theirs" not in held(ledger) and theirs not in json.dumps(ledger.cursors)

    ledger.decisions[(OTHER, COLLECT, HERE)] = (DENY, None)
    rows = held(ledger)
    with pytest.raises(UploadError) as e:
        store.scan(source=OTHER, account_id=SECOND)
    assert e.value.status == 403 and held(ledger) == rows and OTHER not in ledger.cursors
    store.write(10, "still mine")
    assert store.scan() == counts(new=1) and texts(ledger, mine) == ["mine", "still mine"]

    del ledger.decisions[(OTHER, COLLECT, HERE)]
    assert store.start(source=OTHER, account_id=SECOND) == counts(new=1)
    assert texts(ledger, theirs, source=OTHER) == ["theirs"] and texts(ledger, mine, source=OTHER) == [] == texts(ledger, theirs)
    waits(store, "另一个账户", account_id=SECOND)                                # the other account under this source: not taken over


def test_a_source_that_is_closed_during_a_run_keeps_its_position(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    close = lambda: ledger.decisions.update({(SOURCE, ACCESS, ANY): (REVOKE, None)})
    ledger.before_put = close
    assert waits(store, "not_authorized", UploadError).status == 403
    assert waits(store, "not_authorized", UploadError).status == 403            # the bookmark is withheld now: that is not a first run
    del ledger.decisions[(SOURCE, ACCESS, ANY)]
    assert store.scan() == counts(new=1) and texts(ledger, note) == ["A", "B"]


# ───────────── who wrote it ─────────────

def test_possible_authors_are_not_the_last_editor(ledger, tmp_path):
    s = Store(Path(build_primary_notes_fixture(tmp_path / "primary")["note_store_path"]), ledger)
    s.start()
    who = lambda note_id: versions(ledger, note_id)[0][1]
    shared, partner, collision, old = (who(i) for i in ("NOTE-SHARED-EDITS", "NOTE-PARTNER-SHARED", "NOTE-UNMAPPED-COLLISION", "NOTE-PRE2021-UNDATED"))
    hint = lambda replica, user: {"replica": replica, "user_id": user, "source": "replica_map_hint" if user else "unknown_unmapped_replica", "in_clock": True}
    assert shared["creator"] == {"user_id": "__defaultOwner__", "source": "cloudkit_creator_hint"} and partner["creator"]["user_id"] == USER_SAM
    assert shared["possible_authors"] == [hint(REPLICA_YOU_MAC, USER_YOU), hint(REPLICA_SAM_PHONE, USER_SAM)]
    assert partner["possible_authors"] == [hint(REPLICA_SAM_PHONE, USER_SAM), hint(REPLICA_YOU_MAC, USER_YOU), hint(REPLICA_UNKNOWN_A, None)]
    assert collision["possible_authors"] == [hint(REPLICA_UNKNOWN_A, None), hint(REPLICA_UNKNOWN_B, None),          # two unknown devices stay two
                                             {**hint(REPLICA_YOU_MAC, USER_YOU), "in_clock": False}]                # known to the note, not in its text
    assert old["creator"] == {"user_id": None, "source": "unknown"}                                                 # not taken to be the owner of the Mac
    assert all(p["last_editor"] == {"user_id": None, "source": "unknown"} for v in ledger.rows.values() for _, p in v)
    assert shared["has_server_share"] and not any(word in held(ledger) for word in ("@example.test", "1415555", "Collaborator"))      # who it is shared with


TWICE = encode_replica_users([(REPLICA_SAM_PHONE, USER_SAM), (REPLICA_SAM_PHONE, USER_YOU)])
RECORD_ID = {"$class": "CKRecordID", "RecordName": USER_SAM}
HINTS = {"creator": ("ZSERVERRECORDDATA", encode_cloud_record(USER_SAM)), "replica_users": ("ZREPLICAIDTOUSERIDDICTDATA", encode_replica_users([(REPLICA_SAM_PHONE, USER_SAM)]))}


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("part, damage", [
    *((part, damage) for part in HINTS for damage in (b"\x1a\xff", b"", b"bplist00", "text", 7)),
    ("creator", encode_cloud_record(USER_SAM + "\0")), ("creator", encode_cloud_record(" ")), ("creator", encode_cloud_record("$null")),
    *(("creator", encode_keyed_archive({"RecordType": kind, "CreatorUserRecordID": RECORD_ID})) for kind in ("Folder", "cloudkit.share")),     # of something else
    ("creator", encode_keyed_archive({"RecordType": "Note", "CreatorUserRecordID": {**RECORD_ID, "$class": "NSPersonNameComponents"}})),       # a name, not an id
    ("replica_users", encode_replica_users([(REPLICA_SAM_PHONE, "_synth\0_sam")])), ("replica_users", encode_replica_users([(REPLICA_SAM_PHONE, "")])),
    ("replica_users", TWICE),
])
def test_a_damaged_author_hint_names_nobody_and_replaces_nobody(ledger, store, part, damage, known):
    """Without its NUL an id would be another person. Of one device with two users, neither is the one."""
    column, good = HINTS[part]
    note, other = store.note(10, "Plan", "A", **dict(HINTS.values())), store.note(11, "Other", "x")
    if known:
        store.start()
    before = versions(ledger, note)
    store.sql(f"UPDATE {OBJ} SET {column} = ? WHERE Z_PK = 10", damage)
    store.write(11, "y")
    assert (store.scan() if known else store.start()) == counts(new=1 if known else 2, stuck=1) and store.scan() == counts(stuck=1)
    assert store.mark["stuck"] == {note: f"{part}: parse_error_unknown (since {DAY})"} and texts(ledger, other)[-1] == "y"
    if known:
        assert versions(ledger, note) == before
    else:                                                                       # nothing better is known: the text is kept, and the record says what is not known
        (_, p), = versions(ledger, note)
        by_device = {a["replica"]: a["user_id"] for a in p["possible_authors"]}
        assert p["body"] == "A" and p["last_editor"] == {"user_id": None, "source": "unknown"}
        if part == "creator":
            assert p["creator"] == {"user_id": None, "source": "parse_error_unknown"} and by_device[REPLICA_SAM_PHONE] == USER_SAM
        else:
            assert p["creator"]["user_id"] == USER_SAM and by_device == {REPLICA_YOU_MAC: None} and p["possible_authors"][0]["source"] == "parse_error_unknown"
    store.sql(f"UPDATE {OBJ} SET {column} = ? WHERE Z_PK = 10", good)
    assert store.scan() == counts(new=0 if known else 1) and store.mark["stuck"] == {}
    assert versions(ledger, note)[-1][1]["creator"]["user_id"] == USER_SAM


@pytest.mark.parametrize("edited", [False, True], ids=["the hint alone", "with an edit"])
@pytest.mark.parametrize("header", [b"notplist", b"bplist01"])
def test_a_creator_without_the_signature_of_the_format_names_nobody(ledger, store, header, edited):
    """All that follows the first 8 bytes is a healthy archive that names someone else."""
    note, column, someone_else = store.note(10, "Plan", "A", **dict(HINTS.values())), HINTS["creator"][0], encode_cloud_record(USER_YOU)
    store.start()
    entry = store.mark["notes"][note]
    store.sql(f"UPDATE {OBJ} SET {column} = ? WHERE Z_PK = 10", header + someone_else[8:])
    if edited:
        store.write(10, "B")
    assert [store.scan() for _ in range(2)] == [counts(new=int(edited), stuck=1), counts(stuck=1)]
    expected = [("A", set()), *[("B", {"creator"})] * edited]
    assert hinted(ledger, note) == expected and store.mark["stuck"] == {note: f"creator: parse_error_unknown (since {DAY})"}
    assert USER_YOU not in held(ledger) and (store.mark["notes"][note] == entry) is not edited
    repair(store, {"creator"})
    assert [store.scan() for _ in range(2)] == [counts(new=int(edited)), counts()] and store.mark["stuck"] == {}
    assert hinted(ledger, note) == expected + [("B", set())] * edited
    store.sql(f"UPDATE {OBJ} SET {column} = ? WHERE Z_PK = 10", someone_else)     # the control: with its signature it is believed
    assert store.scan() == counts(new=1) and versions(ledger, note)[-1][1]["creator"] == {"user_id": USER_YOU, "source": "cloudkit_creator_hint"}


@pytest.mark.parametrize("unsaid", [[], ["RecordType"], ["$class"], ["RecordType", "$class"]], ids=lambda names: " and ".join(names) or "all is said")
def test_a_record_that_does_not_say_its_types_contradicts_nothing(unsaid):
    archive = plistlib.loads(encode_cloud_record(USER_SAM))
    top = archive["$top"]
    for said in (top, archive["$objects"][top["CreatorUserRecordID"].data]):
        for name in unsaid:
            said.pop(name, None)
    assert record_creator(plistlib.dumps(archive, fmt=plistlib.FMT_BINARY)) == USER_SAM


# part → its field in the payload, what the hint in HINTS says there, and what is said when it cannot be read
SAID = {
    "creator": ("creator", {"user_id": USER_SAM, "source": "cloudkit_creator_hint"}, {"user_id": None, "source": "parse_error_unknown"}),
    "replica_users": ("possible_authors", [{"replica": REPLICA_YOU_MAC, "user_id": None, "source": "unknown_unmapped_replica", "in_clock": True},
                                           {"replica": REPLICA_SAM_PHONE, "user_id": USER_SAM, "source": "replica_map_hint", "in_clock": False}],
                      [{"replica": REPLICA_YOU_MAC, "user_id": None, "source": "parse_error_unknown", "in_clock": True}])}
ONE_OR_BOTH = pytest.mark.parametrize("parts", [{"creator"}, {"replica_users"}, {"creator", "replica_users"}], ids=["creator", "replica_users", "both"])


def hinted(ledger: Ledger, note_id: str) -> list[tuple[str | None, set[str]]]:
    """Each stored version: its text, and the hints it calls unreadable. Every other hint has to say exactly what the healthy one says."""
    out = []
    for _, p in versions(ledger, note_id):
        unread = {part for part, (field, _, unknown) in SAID.items() if p[field] == unknown}
        assert all(p[field] == good for part, (field, good, _) in SAID.items() if part not in unread)
        assert p["last_editor"] == {"user_id": None, "source": "unknown"}
        assert p["replica_map_state"] == ("parse_error_unknown" if "replica_users" in unread else "readable")
        out.append((p["body"], unread))
    return out


def damage(store: Store, parts: set[str], pk: int = 10) -> None:
    for part in parts:
        store.sql(f"UPDATE {OBJ} SET {HINTS[part][0]} = x'00' WHERE Z_PK = ?", pk)


def repair(store: Store, parts: set[str], pk: int = 10) -> None:
    for part in parts:
        store.sql(f"UPDATE {OBJ} SET {HINTS[part][0]} = ? WHERE Z_PK = ?", HINTS[part][1], pk)


@ONE_OR_BOTH
def test_a_text_that_was_seen_is_kept_although_a_hint_cannot_be_read(ledger, store, parts):
    """If it waited for the hint, B would be lost with the next edit, and a hint that is never repaired would hide every later text."""
    note, other = (store.note(pk, "Plan", text, **dict(HINTS.values())) for pk, text in ((10, "A"), (11, "x")))
    store.start()
    mine, theirs = store.mark["notes"][note], store.mark["notes"][other]
    assert len({*mine[3:], *theirs[3:]}) == 4 and USER_SAM not in json.dumps(ledger.cursors)        # the bookmark does not show that the authors are the same
    damage(store, parts)
    store.write(10, "B")
    assert [store.scan() for _ in range(3)] == [counts(new=1, stuck=1), counts(stuck=1), counts(stuck=1)]
    assert hinted(ledger, note) == [("A", set()), ("B", parts)] and store.mark["notes"][note][2] == sorted({"body", *HINTS} - parts)
    assert store.mark["stuck"] == {note: ", ".join(f"{part}: parse_error_unknown" for part in sorted(parts)) + f" (since {DAY})"}
    repair(store, parts)
    store.write(10, "C")
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()] and store.mark["stuck"] == {}
    assert hinted(ledger, note) == [("A", set()), ("B", parts), ("C", set())]
    assert hinted(ledger, other) == [("x", set())] and store.mark["notes"][other] == theirs


@ONE_OR_BOTH
def test_a_repaired_hint_of_the_same_text_is_a_version_that_has_it(ledger, store, parts):
    note = store.note(10, "Plan", "A", **dict(HINTS.values()))
    store.start()
    damage(store, parts)
    store.write(10, "B")
    store.scan()
    expected = [("A", set()), ("B", parts)]
    for left in ({"replica_users"}, set()) if len(parts) == 2 else (set(),):    # of two, one after the other: what is known again does not wait
        repair(store, parts - left)
        assert [store.scan() for _ in range(2)] == [counts(new=1, stuck=len(left)), counts(stuck=len(left))]
        expected.append(("B", left))
        assert hinted(ledger, note) == expected and store.mark["stuck"] == {note: f"{part}: parse_error_unknown (since {DAY})" for part in left}


@pytest.mark.parametrize("repaired", [False, True], ids=["still damaged", "repaired with the return"])
@ONE_OR_BOTH
def test_a_return_to_the_first_text_is_seen_with_a_damaged_hint_too(ledger, store, parts, repaired):
    note = store.note(10, "Plan", "A", **dict(HINTS.values()))
    store.start()
    damage(store, parts)
    store.write(10, "B")
    store.scan()
    store.write(10, "A")
    if not repaired:                                                            # the first version has the hint, and it is not copied into this one
        assert [store.scan() for _ in range(2)] == [counts(new=1, stuck=1), counts(stuck=1)]
        assert hinted(ledger, note) == [("A", set()), ("B", parts), ("A", parts)]
    repair(store, parts)
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()]
    assert hinted(ledger, note) == [("A", set()), ("B", parts), *([] if repaired else [("A", parts)]), ("A", set())]


def test_a_hint_that_fails_alone_keeps_the_version_that_has_it(ledger, store):
    """In any order and together: the last version says more than this scan could."""
    note = store.note(10, "Plan", "A", **dict(HINTS.values()))
    store.start()
    entry = store.mark["notes"][note]
    for parts in ({"creator"}, {"replica_users"}, {"creator", "replica_users"}):
        repair(store, HINTS.keys())
        damage(store, parts)
        assert [store.scan() for _ in range(2)] == [counts(stuck=1)] * 2
        assert hinted(ledger, note) == [("A", set())] and store.mark["notes"][note] == entry
    store.write(10, "B")                                                        # an edit that comes later than the damage is seen as well
    assert store.scan() == counts(new=1, stuck=1) and hinted(ledger, note) == [("A", set()), ("B", set(HINTS))]


@pytest.mark.parametrize("left", HINTS)
def test_stuck_names_only_the_hint_that_cannot_be_read_now(ledger, store, left):
    """One of two is repaired. Until that is delivered the bookmark says the old reason, and the note on the other page keeps its own."""
    note, other = (store.note(pk, "Plan", "A", **dict(HINTS.values())) for pk in (10, 11))
    store.start()
    for pk in (10, 11):
        damage(store, HINTS.keys(), pk)
    both = f"creator: parse_error_unknown, replica_users: parse_error_unknown (since {DAY})"
    assert store.scan(page=1) == counts(stuck=2) and store.mark["stuck"] == {note: both, other: both}
    repair(store, HINTS.keys() - {left})
    with pytest.raises(httpx.ReadError):
        store.scan(client=Breaks(ledger, 1, taken=False), page=1, today=NEXT_DAY)
    assert store.mark["stuck"] == {note: both, other: both}
    for today in (NEXT_DAY, "2026-12-11"):
        assert store.scan(page=1, today=today) == counts(stuck=2)
        assert store.mark["stuck"] == {note: f"{left}: parse_error_unknown (since {NEXT_DAY})", other: both}
    repair(store, {left})
    assert store.scan(page=1) == counts(stuck=1) and store.mark["stuck"] == {other: both}
    repair(store, HINTS.keys(), 11)
    assert store.scan(page=1) == counts() and store.mark["stuck"] == {}
    assert hinted(ledger, note) == hinted(ledger, other) == [("A", set())]


@pytest.mark.parametrize("part, other, changed", [
    ("creator", "replica_users", encode_replica_users([(REPLICA_SAM_PHONE, USER_SAM), (REPLICA_YOU_MAC, USER_YOU)])),
    ("replica_users", "creator", encode_cloud_record(USER_YOU))])
def test_a_damaged_hint_does_not_hide_a_change_of_the_other(ledger, store, part, other, changed):
    note = store.note(10, "Plan", "A", **dict(HINTS.values()))
    store.start()
    damage(store, {part})
    store.sql(f"UPDATE {OBJ} SET {HINTS[other][0]} = ? WHERE Z_PK = 10", changed)
    assert [store.scan() for _ in range(2)] == [counts(new=1, stuck=1), counts(stuck=1)]
    repair(store, {part})
    assert store.scan() == counts(new=1) and store.mark["stuck"] == {}
    first, blind, last = (p for _, p in versions(ledger, note))
    (field, good, unknown), new = SAID[part], SAID[other][0]
    assert [p[field] for p in (first, blind, last)] == [good, unknown, good]
    assert first[new] == SAID[other][1] and blind[new] == last[new]
    if other == "creator":
        assert last["creator"] == {"user_id": USER_YOU, "source": "cloudkit_creator_hint"}
    else:
        assert {a["replica"]: a["user_id"] for a in last["possible_authors"]} == {REPLICA_YOU_MAC: USER_YOU, REPLICA_SAM_PHONE: USER_SAM}


def test_a_hint_that_is_gone_is_said_as_such_and_a_locked_body_lists_no_device(ledger, store):
    note = store.note(10, "Plan", "A", **dict(HINTS.values()))
    store.start()
    devices = lambda n: [(a["user_id"], a["in_clock"]) for a in versions(ledger, note)[n][1]["possible_authors"]]
    assert devices(0) == [(None, True), (USER_SAM, False)]
    store.sql(f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = 1 WHERE Z_PK = 10")
    assert store.scan() == counts(new=1) and devices(1) == [(USER_SAM, None)]     # the body was not read, so it is not known if the device is in it
    store.sql(f"UPDATE {OBJ} SET ZSERVERRECORDDATA = NULL WHERE Z_PK = 10")
    assert store.scan() == counts(new=1) and versions(ledger, note)[2][1]["creator"] == {"user_id": None, "source": "unknown"}


@pytest.mark.parametrize("locked, zdata, devices", [
    (1, body("A"), []), (0, encode_note_zdata([], [{"text": "new", "replica": 1, "at": NOON}]), []), (0, encode_note_zdata([], []), []),
    (0, body("A"), [REPLICA_YOU_MAC]),
], ids=["locked", "no clock", "empty", "clock"])
def test_a_map_that_cannot_be_read_is_not_an_empty_one(ledger, store, locked, zdata, devices):
    """Also when the body lists no device that it could be said of. An empty map was read, and a note without a map is a third thing."""
    note = store.note(10, "Plan", "", ZISPASSWORDPROTECTED=locked, **dict(HINTS.values()))
    store.write(10, zdata)
    store.start()
    entry, column = store.mark["notes"][note], HINTS["replica_users"][0]
    change = lambda name, value: store.sql(f"UPDATE {OBJ} SET {name} = ? WHERE Z_PK = 10", value)
    change(column, b"\x08\x80")
    assert store.scan() == counts(stuck=1) and store.mark["notes"][note] == entry            # nothing else is new: the version with the map stays the last
    change("ZTITLE1", "Renamed")
    assert [store.scan() for _ in range(2)] == [counts(new=1, stuck=1), counts(stuck=1)]
    assert store.mark["notes"][note][2] == ["body", "creator"] and store.mark["stuck"] == {note: f"replica_users: parse_error_unknown (since {DAY})"}
    change(column, encode_replica_users([]))
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()]
    assert store.mark["notes"][note][2] == ["body", "creator", "replica_users"] and store.mark["stuck"] == {}
    change(column, None)
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()]
    seen = [p for _, p in versions(ledger, note)]
    assert [(p["title"], p["replica_map_state"]) for p in seen] == [("Plan", "readable"), ("Renamed", "parse_error_unknown"), ("Renamed", "readable"), ("Renamed", "absent")]
    assert [[(a["replica"], a["user_id"], a["source"]) for a in p["possible_authors"]] for p in seen[1:]] == [
        [(device, None, source) for device in devices] for source in ("parse_error_unknown", "unknown_unmapped_replica", "unknown_unmapped_replica")]


def test_the_order_of_the_map_says_nothing_and_the_order_of_the_clock_is_kept(ledger, store):
    pairs = [(REPLICA_SAM_PHONE, USER_SAM), (REPLICA_YOU_MAC, USER_YOU), (REPLICA_UNKNOWN_A, USER_YOU)]
    column = HINTS["replica_users"][0]
    locked, note = (store.note(pk, "Plan", "A", ZISPASSWORDPROTECTED=lock, **{column: encode_replica_users(pairs)}) for pk, lock in ((10, 1), (11, 0)))
    devices = lambda note_id: [a["replica"] for a in versions(ledger, note_id)[-1][1]["possible_authors"]]
    store.start()
    store.sql(f"UPDATE {OBJ} SET {column} = ? WHERE Z_ENT = 12", encode_replica_users(pairs[::-1]))
    assert store.scan() == counts()
    assert devices(locked) == sorted(d for d, _ in pairs) and devices(note) == [REPLICA_YOU_MAC, *sorted([REPLICA_SAM_PHONE, REPLICA_UNKNOWN_A])]
    for clock in ([REPLICA_SAM_PHONE, REPLICA_YOU_MAC], [REPLICA_YOU_MAC, REPLICA_SAM_PHONE]):
        store.write(11, encode_note_zdata(clock, [{"text": "A", "replica": 1, "at": NOON}]))
        assert [store.scan() for _ in range(2)] == [counts(new=1), counts()] and devices(note) == [*clock, REPLICA_UNKNOWN_A]


# ───────────── a library that is back ─────────────

@pytest.fixture()
def elsewhere(ledger, tmp_path) -> Store:
    """Another library of the same account. Its note has the id of the first one in `store`."""
    s = Store(tmp_path / "elsewhere" / "NoteStore.sqlite", ledger, born=B)
    s.note(10, "Plan", "from elsewhere")
    return s


def away(store: Store, elsewhere: Store) -> None:
    """The other library is used, then this one is there again. The owner confirms each that was used before. The next scan is the first after the return."""
    try:
        store.scan(path=elsewhere.path)
    except Pending as e:
        store.ledger.confirm(*e.ask)
        store.scan(path=elsewhere.path)
    ask = waits(store, "以前用过的库").ask
    assert ask[2] == "library"
    store.ledger.confirm(*ask)


def but_lost(receipt: dict) -> dict:
    """What a library had in `stuck` when it was left is counted by streams.py, not here."""
    return receipt | {"lost": 0}


@AFTER_THE_COPY
def test_a_copy_of_the_library_that_another_run_left_is_not_a_return(ledger, store, elsewhere, at):
    """The owner is not asked to confirm it, and the library that is used now goes on."""
    note = store.note(10, "Plan", "A")
    store.start()
    with pytest.raises(Pending, match="别的进程") as e:
        store.scan(client=Overtaken(ledger, at, lambda: store.scan(path=elsewhere.path)))
    assert e.value.ask is None and "down" not in store.mark and store.scan(path=elsewhere.path) == counts()
    assert (texts(ledger, note), texts(ledger, note, library=B)) == (["A"], ["from elsewhere"])


def test_another_library_with_the_same_id_is_not_the_one_that_was_left(ledger, store, elsewhere):
    """What the first library had says nothing about this note, and this note nothing about the first library."""
    note = store.note(10, "Plan", "A")
    store.start()
    elsewhere.write(10, b"\x00\xff")
    assert store.scan(path=elsewhere.path) == counts(new=1, stuck=1)
    assert (texts(ledger, note), texts(ledger, note, library=B)) == (["A"], [None])


@pytest.mark.parametrize("part", ["body", *HINTS])
def test_a_library_that_is_back_keeps_what_it_was_left_with(ledger, store, elsewhere, part):
    """It is sent from the start again. What cannot be read now does not replace what the ledger had when the library was left, however often that was."""
    note, other = (store.note(pk, "Plan", "A", **dict(HINTS.values())) for pk in (10, 11))
    store.start()
    before = versions(ledger, note)
    damage(store, {part} & HINTS.keys())
    if part == "body":
        store.write(10, b"\x00\xff")
    for _ in range(2):
        away(store, elsewhere)
        assert [but_lost(store.scan()) for _ in range(2)] == [counts(same=1, stuck=1), counts(stuck=1)]
        assert store.mark["stuck"].keys() == {note} and store.mark["stuck"][note].startswith(f"{part}: ")
        assert versions(ledger, note) == before and len(versions(ledger, other)) == 1

    repair(store, {part} & HINTS.keys())
    store.write(10, "A")
    assert [but_lost(store.scan()) for _ in range(2)] == [counts(same=1), counts()] and store.mark["stuck"] == {} and versions(ledger, note) == before
    store.write(10, "B")
    assert but_lost(store.scan()) == counts(new=1) and texts(ledger, note) == ["A", "B"]


@BROKEN
def test_a_library_that_is_back_but_cannot_be_read_keeps_the_owners_answer(ledger, store, elsewhere, tmp_path, breaks, repairs, why):
    """The bookmark stays with the library that was read last. Once the first one can be read, the owner is not asked again."""
    note, _ = store.note(10, "Plan", "A"), store.note(11, "New", "x")
    store.start()
    away(store, elsewhere)
    answer, current = store.mark["confirmed_by_owner"], store.mark["library"]
    store.sql(breaks)
    waits(store, "FileNotFoundError", path=tmp_path / "nowhere" / "NoteStore.sqlite")
    for _ in range(2):
        waits(store, why)
        assert (store.mark["confirmed_by_owner"], store.mark["library"]) == (answer, current) and why in store.mark["down"]["why"]
    store.sql(repairs)
    assert [store.scan() for _ in range(2)] == [counts(same=2), counts()] and not {"confirmed_by_owner", "down"} & store.mark.keys()
    assert store.mark["library"] != current and (texts(ledger, note), texts(ledger, note, library=B)) == (["A"], ["from elsewhere"])


def test_a_text_that_is_corrected_after_the_return_is_a_version(ledger, store, elsewhere):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, b"\x00\xff")
    away(store, elsewhere)
    assert store.scan() == counts(stuck=1)
    store.write(10, "A, corrected")
    assert [store.scan() for _ in range(2)] == [counts(new=1), counts()] and texts(ledger, note) == ["A", "A, corrected"]
    store.write(10, b"\x00\xff")                                               # from here on it is the corrected text that is kept
    assert store.scan() == counts(stuck=1) and texts(ledger, note) == ["A", "A, corrected"]


@pytest.mark.parametrize("taken", [False, True], ids=["before it was stored", "after it was stored"])
@pytest.mark.parametrize("at", [1, 2, 3])
def test_an_interrupted_return_forgets_nothing(ledger, store, elsewhere, at, taken):
    """Some notes are sent again and some are not yet. Then none of them can be read."""
    notes = [store.note(pk, f"Note {pk}", f"text {pk}") for pk in (10, 11, 12)]
    store.start()
    before = [versions(ledger, n) for n in notes]
    away(store, elsewhere)
    with pytest.raises(httpx.ReadError):
        store.scan(client=Breaks(ledger, at, taken), page=1)
    for pk in (10, 11, 12):
        store.write(pk, b"\x00\xff")
    assert store.scan() == counts(stuck=3) and [versions(ledger, n) for n in notes] == before
    for pk in (10, 11, 12):
        store.write(pk, f"text {pk}")
    assert store.scan() == counts(same=3 - (at if taken else at - 1)) and [versions(ledger, n) for n in notes] == before
    for pk in (10, 11, 12):
        store.write(pk, f"new {pk}")
    assert store.scan() == counts(new=3) and [texts(ledger, n) for n in notes] == [[f"text {pk}", f"new {pk}"] for pk in (10, 11, 12)]


def test_a_note_that_the_library_does_not_have_when_it_is_back_is_missing(ledger, store, elsewhere):
    """The ledger has them: not lost, not new. If one is listed again, what it said before still counts."""
    early, late, broken = (store.note(pk, "Plan", f"text {pk}") for pk in (10, 11, 12))
    store.start()
    store.sql(f"UPDATE {OBJ} SET Z_ENT = 99, ZIDENTIFIER = 'HIDDEN-' || Z_PK WHERE Z_PK = 10")
    assert store.scan() == counts(missing=1)
    since = store.mark["missing"][early]
    store.sql(f"UPDATE {OBJ} SET Z_ENT = 99, ZIDENTIFIER = 'HIDDEN-' || Z_PK WHERE Z_PK = 11")
    store.write(12, b"\x00\xff")
    away(store, elsewhere)
    assert store.scan() == counts(stuck=1, missing=2)
    first = store.mark["scan_ms"]
    store.sql(f"UPDATE {OBJ} SET Z_ENT = 99, ZIDENTIFIER = 'HIDDEN-' || Z_PK WHERE Z_PK = 12")
    assert store.scan() == counts(missing=3) and store.mark["missing"] == {early: since, late: first, broken: store.mark["scan_ms"]}

    store.sql(f"UPDATE {OBJ} SET Z_ENT = 12, ZIDENTIFIER = 'NOTE-' || Z_PK WHERE Z_PK IN (10, 11)")
    store.write(10, b"\x00\xff")
    assert store.scan() == counts(same=1, stuck=1, missing=1) and [texts(ledger, i) for i in (early, late, broken)] == [["text 10"], ["text 11"], ["text 12"]]
    store.write(10, "found")
    assert store.scan() == counts(new=1, missing=1) and texts(ledger, early) == ["text 10", "found"]


# ───────────── the #40 fixture: one bad value holds one note ─────────────

SHARED, PARTNER = "NOTE-SHARED-EDITS", "NOTE-PARTNER-SHARED"        # row 10 with the attachments 30, 32, 34, and row 11 with 35 to 37


@pytest.fixture()
def primary(ledger, tmp_path) -> Store:
    s = Store(Path(build_primary_notes_fixture(tmp_path / "primary")["note_store_path"]), ledger)
    s.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER) VALUES (90, 14, '{SECOND}')")
    return s


def register(store, *rows: tuple) -> None:
    """Z_PRIMARYKEY says exactly this. It takes any value here, and any number twice."""
    store.sql("DROP TABLE Z_PRIMARYKEY")
    store.sql("CREATE TABLE Z_PRIMARYKEY (Z_ENT, Z_NAME)")
    for row in rows:
        store.sql("INSERT INTO Z_PRIMARYKEY VALUES (?, ?)", *row)


HEALTHY = [(number, name) for name, number in KINDS.items()]


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
@pytest.mark.parametrize("role, rows", [
    *((role, [*HEALTHY, (52, role)]) for role in KINDS), *((role, [(52, role), *HEALTHY]) for role in ("ICNote", "ICAccount")),
    *((role, [row for row in HEALTHY if row[1] != role] + left) for role in ("ICNote", "ICAccount", "ICFolder")
      for left in ([], [(None, role)], [(str(KINDS[role]), role)], [(KINDS[role], role), (KINDS[role], "ICOther")])),
], ids=lambda v: v if isinstance(v, str) else None)
def test_a_kind_of_row_without_one_number_of_its_own_stops_the_scan(ledger, primary, role, rows, known):
    """With a wrong number the store looks as if it had no notes, or as if every note had left its folder."""
    if known:
        primary.start()
        primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    elif role != "ICAccount":                                                   # the owner is asked first. Without an account there is nothing to ask
        with pytest.raises(Pending) as e:
            primary.scan()
        ledger.confirm(*e.value.ask)
    before, mark = held(ledger), dict(primary.mark) if known else {}
    register(primary, *rows)
    for _ in range(2):
        with pytest.raises(NotNow, match="哪个账户" if role == "ICAccount" else f"Z_PRIMARYKEY does not give one number of its own to {role}$"):
            primary.scan()
        now = dict(ledger.cursors.get(SOURCE, {}).get("notes", {}))
        down = now.pop("down", None)
        assert held(ledger) == before and (now == mark if known else not {"scan_ms", "notes", "missing", "stuck", "lost"} & now.keys())
        # whose bookmark it is could not be said, or there is no position yet that could stand still: only the error says it
        assert down is None if role == "ICAccount" or not known else role in down["why"]
    register(primary, *HEALTHY)
    assert (primary.start() if role == "ICAccount" and not known else primary.scan()) == counts(new=1 if known else 15, stuck=5)
    assert "down" not in primary.mark and primary.scan() == counts(stuck=5)
    assert {p["folder_id"] for v in ledger.rows.values() for _, p in v} == {"FOLDER-NOTES", "FOLDER-SHARED-SAM", "FOLDER-TRASH"}


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known notes"])
def test_a_wrong_number_for_folders_takes_no_note_out_of_its_folder(ledger, primary, known):
    """52 is one number of its own, but no folder has it. Row 12 is in no folder, so the number says nothing about it."""
    primary.sql(f"UPDATE {OBJ} SET ZFOLDER = NULL WHERE Z_PK = 12")
    if known:
        assert primary.start() == counts(new=15, stuck=5)
    before = held(ledger)
    primary.sql("UPDATE Z_PRIMARYKEY SET Z_ENT = 52 WHERE Z_NAME = 'ICFolder'")
    assert (primary.scan() if known else primary.start()) == counts(new=0 if known else 1, stuck=14) and primary.scan() == counts(stuck=14)
    assert set(primary.mark["stuck"].values()) == {f"its link to the folder does not resolve (since {DAY})"} and "NOTE-ALL-DELETED-SESSION" not in primary.mark["stuck"]
    assert held(ledger) == before if known else len(ledger.rows) == 1
    primary.sql("UPDATE Z_PRIMARYKEY SET Z_ENT = 15 WHERE Z_NAME = 'ICFolder'")
    assert primary.scan() == counts(new=0 if known else 14, stuck=5) and primary.scan() == counts(stuck=5)
    assert [p["folder_trash"] for _, p in versions(ledger, "NOTE-TRASH-FOLDER")] == [True] and all(len(v) == 1 for v in ledger.rows.values())


def test_a_wrong_number_for_attachments_removes_none(ledger, primary):
    """Also not the one that is marked as deleted (row 38): a row that is not known to be an attachment does not say that one was deleted."""
    primary.start()
    before = held(ledger)
    for number, stuck in ((52, 8), (5, 5)):
        primary.sql("UPDATE Z_PRIMARYKEY SET Z_ENT = ? WHERE Z_NAME = 'ICAttachment'", number)
        assert primary.scan() == counts(stuck=stuck) and held(ledger) == before


@pytest.mark.parametrize("one, two, stuck", [("ICNote", "ICFolder", 15), ("ICAttachment", "ICMedia", 8)])
def test_two_kinds_whose_numbers_changed_places_take_nothing_away(ledger, primary, one, two, stuck):
    """Every row says it is of another known kind, but it still has the link that only its own kind has."""
    primary.start()
    before, swapped = held(ledger), KINDS | {one: KINDS[two], two: KINDS[one]}
    register(primary, *((number, name) for name, number in swapped.items()))
    assert [primary.scan() for _ in range(2)] == [counts(stuck=stuck)] * 2 and held(ledger) == before
    register(primary, *HEALTHY)
    assert primary.scan() == counts(stuck=5) and held(ledger) == before


def test_kinds_of_rows_that_are_not_read_may_be_registered_in_any_way(ledger, primary):
    register(primary, *HEALTHY, (9, "ICInlineAttachment"), (52, "ICInlineAttachment"), (60, "ICOther"), (60, "ICAnother"), (None, "ICUnset"), (61, None))
    assert primary.start() == counts(new=15, stuck=5) and primary.scan() == counts(stuck=5)


@pytest.mark.parametrize("known", [False, True], ids=["first scan", "known note"])
@pytest.mark.parametrize("change, why", [
    *((f"UPDATE {OBJ} SET ZIDENTIFIER = {value} WHERE Z_PK = 30", "attachment: no usable id") for value in ("''", "' '", "NULL", "'IMG' || char(0)", "x'494d47'")),
    (f"UPDATE {OBJ} SET ZIDENTIFIER = 'IMG-CLOUD-MISSING' WHERE Z_PK = 30", "attachment: two have the same id"),
    *((f"UPDATE {OBJ} SET ZTITLE = {value} WHERE Z_PK = 30", "attachments: text that cannot be stored unchanged") for value in ("'a' || char(0) || 'b'", "CAST(x'61ff' AS TEXT)")),
    (f"UPDATE {OBJ} SET ZTITLE = x'61' WHERE Z_PK = 30", "title: unexpected bytes"),
    (f"UPDATE {OBJ} SET ZTITLE1 = 'a' || char(0) || 'b' WHERE Z_PK = 10", "title: text that cannot be stored unchanged"),
    *((f"UPDATE {OBJ} SET ZMARKEDFORDELETION = {flag} WHERE Z_PK = {pk}", "marked_for_deletion: not 0, 1 or unset") for pk in (10, 30) for flag in ("2", "'yes'")),
    (f"UPDATE {OBJ} SET ZISPASSWORDPROTECTED = 2 WHERE Z_PK = 10", "locked: not 0, 1 or unset"),
    (f"UPDATE {OBJ} SET ZISPINNED = -1 WHERE Z_PK = 10", "pinned: not 0, 1 or unset"),
    (f"UPDATE {OBJ} SET ZMODIFICATIONDATE1 = 9e999 WHERE Z_PK = 10", "modified_apple: unexpected float"),
    *((f"UPDATE {OBJ} SET ZACCOUNT1 = {owner} WHERE Z_PK = 30", "an attachment does not belong to the account") for owner in ("NULL", "90")),
    *((f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZACCOUNT7) VALUES (981, {kind}, '{SHARED}', {owner})", "its ZIDENTIFIER is not unique")
      for kind, owner in ((12, "NULL"), ("NULL", "NULL"), (99, "NULL"), (15, 1))),          # a note, two of no known kind, a folder with the link of a note
    ("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (10, x'00')", "it has two bodies"),
    *((f"UPDATE {OBJ} SET ZFOLDER = {row} WHERE Z_PK = 10", "its link to the folder does not resolve") for row in ("9999", "0", "1", "'gone'")),     # 1 is an account
])
def test_a_bad_value_holds_its_note_and_the_last_good_version(ledger, primary, tmp_path, change, why, known):
    good = shutil.copy(primary.path, tmp_path / "good")
    if known:
        assert primary.start() == counts(new=15, stuck=5)
    before, entry = versions(ledger, SHARED), primary.mark["notes"][SHARED] if known else None
    primary.sql(change)
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    if known:                                                                   # a save that breaks changes nothing about this
        with pytest.raises(httpx.ReadError):
            primary.scan(client=Breaks(ledger, 1, taken=False))
    assert (primary.scan() if known else primary.start()) == counts(new=1 if known else 14, stuck=6)
    assert primary.scan(today="2026-12-10") == counts(stuck=6)
    assert primary.mark["stuck"].keys() == UNREADABLE | {SHARED} and primary.mark["stuck"][SHARED] == f"{why} (since {DAY})"
    assert versions(ledger, SHARED) == before and primary.mark["notes"].get(SHARED) == entry and SHARED not in primary.mark["missing"]
    assert versions(ledger, PARTNER)[-1][1]["title"] == "Good news"
    shutil.copy(good, primary.path)
    assert primary.scan() == counts(new=1 if known else 2, stuck=5) and len(versions(ledger, SHARED)) == 1      # row 11 has its old title again


@pytest.mark.parametrize("part", HINTS)
@pytest.mark.parametrize("change, why", [
    ("UPDATE ZICNOTEDATA SET ZDATA = x'00ff' WHERE ZNOTE = 10", "body: corrupt_decode_error, {part}: parse_error_unknown"),
    (f"UPDATE {OBJ} SET ZNOTE = NULL WHERE Z_PK = 30", "attachment IMG-DOWNLOADED: its link to the note does not resolve, {part}: parse_error_unknown"),
    (f"UPDATE {OBJ} SET ZTITLE1 = 'a' || char(0) || 'b' WHERE Z_PK = 10", "title: text that cannot be stored unchanged"),
    (f"UPDATE {OBJ} SET ZACCOUNT7 = NULL WHERE Z_PK = 10", "it cannot be placed in an account"),
], ids=["body", "attachment", "title", "owner"])
def test_a_damaged_hint_does_not_let_a_worse_problem_through(ledger, primary, tmp_path, change, why, part):
    good = shutil.copy(primary.path, tmp_path / "good")
    primary.start()
    before, entry = versions(ledger, SHARED), primary.mark["notes"][SHARED]

    def edit() -> None:
        damage(primary, {part})
        primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 10")

    edit()
    primary.sql(change)
    assert [primary.scan() for _ in range(2)] == [counts(stuck=6)] * 2 and primary.mark["stuck"][SHARED] == f"{why.format(part=part)} (since {DAY})"
    assert versions(ledger, SHARED) == before and primary.mark["notes"][SHARED] == entry
    shutil.copy(good, primary.path)
    edit()                                                                      # the same without the worse problem
    assert primary.scan() == counts(new=1, stuck=6) and versions(ledger, SHARED)[-1][1]["title"] == "Good news"


@pytest.mark.parametrize("change", ["ZACCOUNT7 = NULL", "ZACCOUNT7 = 999", "ZACCOUNT7 = 90", "Z_ENT = NULL", "Z_ENT = 99", "Z_ENT = 15"])
def test_a_note_whose_owner_is_not_certain_is_neither_missing_nor_new(ledger, primary, change):
    primary.start()
    before = held(ledger)
    primary.sql(f"UPDATE {OBJ} SET {change} WHERE Z_PK = 10")
    assert primary.scan() == counts(stuck=6) and SHARED in primary.mark["stuck"] and primary.mark["missing"] == {} and held(ledger) == before
    primary.sql(f"UPDATE {OBJ} SET ZACCOUNT7 = 1, Z_ENT = 12 WHERE Z_PK = 10")
    assert primary.scan() == counts(stuck=5) and held(ledger) == before


@pytest.mark.parametrize("change", ["ZNOTE = NULL", "ZNOTE = 999", "ZNOTE = NULL, ZACCOUNT1 = NULL", "Z_ENT = NULL", "Z_ENT = 99, ZNOTE = NULL", "Z_ENT = 11"])
def test_an_attachment_that_lost_its_note_is_not_a_removal(ledger, primary, change):
    primary.start()
    before = held(ledger)
    primary.sql(f"UPDATE {OBJ} SET {change} WHERE Z_PK = 30")
    assert primary.scan() == counts(stuck=6) and held(ledger) == before
    assert primary.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: its link to the note does not resolve (since {DAY})"
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = 5, ZNOTE = 10, ZACCOUNT1 = 1 WHERE Z_PK = 30")
    assert primary.scan() == counts(stuck=5) and held(ledger) == before


def test_an_attachment_that_lost_its_note_while_the_library_was_away_is_not_a_removal(ledger, primary, elsewhere):
    primary.start()
    before = versions(ledger, SHARED)
    primary.sql(f"UPDATE {OBJ} SET ZNOTE = NULL WHERE Z_PK = 30")
    away(primary, elsewhere)
    assert [but_lost(primary.scan()) for _ in range(2)] == [counts(same=14, stuck=6), counts(stuck=6)] and versions(ledger, SHARED) == before
    assert primary.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: its link to the note does not resolve (since {DAY})"
    primary.sql(f"UPDATE {OBJ} SET ZNOTE = 10 WHERE Z_PK = 30")
    assert but_lost(primary.scan()) == counts(same=1, stuck=5) and versions(ledger, SHARED) == before


# A row that lost its id together with what says of which kind it is, or where it belongs. 15 is a folder and 11 a media row
NO_ID = pytest.mark.parametrize("value", ["NULL", "' '"], ids=["no id", "blank id"])
NOTE_WITHOUT_ID = pytest.mark.parametrize("kind", ["NULL", "99", "15"], ids=["no kind", "no such kind", "folder"])
ATTACHMENT_WITHOUT_ID = pytest.mark.parametrize("change", ["Z_ENT = NULL", "Z_ENT = 99", "Z_ENT = 11", "ZNOTE = NULL", "Z_ENT = 99, ZNOTE = NULL"])
NOT_LISTED = f"it is not listed, but the listing may not be complete (since {DAY})"


@pytest.mark.parametrize("delivered", [True, False], ids=["delivered", "never delivered"])
@NOTE_WITHOUT_ID
@NO_ID
def test_a_row_without_an_id_that_can_be_a_note_is_no_proof_that_one_is_gone(ledger, primary, kind, value, delivered):
    """It still has the body, the folder and the account of note 10. That is no name, but it is a row that the listing cannot account for."""
    if not delivered:
        primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = x'30' WHERE Z_PK = 10")
    assert primary.start() == counts(new=14 + delivered, stuck=6 - delivered)
    before, entry = versions(ledger, SHARED), primary.mark["notes"].get(SHARED)
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = {kind}, ZIDENTIFIER = {value} WHERE Z_PK = 10")
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert [primary.scan() for _ in range(2)] == [counts(new=1, stuck=6), counts(stuck=6)]                    # the others go on
    assert primary.mark["stuck"].keys() == UNREADABLE | {SHARED} and primary.mark["stuck"][SHARED] == NOT_LISTED
    assert versions(ledger, SHARED) == before and primary.mark["notes"].get(SHARED) == entry and primary.mark["missing"] == {} and "lost" not in primary.mark

    primary.sql(f"UPDATE {OBJ} SET Z_ENT = 12, ZIDENTIFIER = '{SHARED}', ZTITLE1 = 'Shared Architecture Note' WHERE Z_PK = 10")
    assert [primary.scan() for _ in range(2)] == [counts(new=not delivered, stuck=5), counts(stuck=5)]
    assert len(versions(ledger, SHARED)) == 1 and "lost" not in primary.mark
    primary.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the control: no row is left that could be it
    assert primary.scan() == counts(stuck=5, missing=1) and primary.mark["missing"].keys() == {SHARED}


def test_a_note_that_is_gone_waits_only_for_a_row_that_can_be_it(ledger, primary):
    """Rows 40, 91 and 92 have no id either, but one is of another known kind and the others are a note and an attachment of another account."""
    primary.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = NULL WHERE Z_PK = 40")
    primary.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZACCOUNT7) VALUES (91, 12, 90)")
    primary.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZNOTE, ZACCOUNT1) VALUES (92, 5, 91, 90)")
    primary.start()
    primary.sql(f"DELETE FROM {OBJ} WHERE Z_PK IN (12, 30)")
    assert primary.scan() == counts(new=1, stuck=5, missing=1) and primary.mark["missing"].keys() == {"NOTE-ALL-DELETED-SESSION"}
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = NULL, ZIDENTIFIER = NULL WHERE Z_PK = 10")
    primary.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 13")                          # one row, three notes that it can be: nothing says which
    assert primary.scan() == counts(stuck=8) and primary.mark["stuck"].keys() == UNREADABLE | {SHARED, "NOTE-ALL-DELETED-SESSION", "NOTE-EMPTY-VALID"}
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = 12, ZIDENTIFIER = '{SHARED}' WHERE Z_PK = 10")
    assert primary.scan() == counts(stuck=5, missing=2) and primary.mark["missing"].keys() == {"NOTE-ALL-DELETED-SESSION", "NOTE-EMPTY-VALID"}


@NOTE_WITHOUT_ID
def test_a_row_without_an_id_on_the_first_scan_is_named_nowhere(ledger, primary, caplog, kind):
    """No bookmark can name it. Row 981 has an id, but nothing says whose it is. The machine that runs the scan is told how many were left out."""
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = {kind}, ZIDENTIFIER = NULL WHERE Z_PK = 10")
    primary.sql(f"INSERT INTO {OBJ} (Z_PK, Z_ENT, ZIDENTIFIER, ZTITLE1, ZACCOUNT7) VALUES (981, {kind}, 'STRANGER', 'Private title', 90)")
    assert primary.start() == counts(new=14, stuck=5) and primary.mark["stuck"].keys() == UNREADABLE and "lost" not in primary.mark
    assert [r.getMessage() for r in caplog.records] == ["2 notes without a known account were left out"]
    assert not any(word in held(ledger) + json.dumps(ledger.cursors) for word in ("STRANGER", "Private title"))
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = 12, ZIDENTIFIER = '{SHARED}' WHERE Z_PK = 10")
    assert primary.scan() == counts(new=1, stuck=5)


@ATTACHMENT_WITHOUT_ID
@NO_ID
def test_an_attachment_that_lost_its_id_too_is_not_a_removal(ledger, primary, change, value):
    primary.start()
    before, entry = versions(ledger, SHARED), primary.mark["notes"][SHARED]
    primary.sql(f"UPDATE {OBJ} SET {change}, ZIDENTIFIER = {value} WHERE Z_PK = 30")
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert [primary.scan() for _ in range(2)] == [counts(new=1, stuck=6), counts(stuck=6)]                    # note 11 misses none of its own
    assert primary.mark["stuck"][SHARED] == f"attachment IMG-DOWNLOADED: {NOT_LISTED}" and PARTNER not in primary.mark["stuck"]
    assert versions(ledger, SHARED) == before and primary.mark["notes"][SHARED] == entry
    primary.sql(f"UPDATE {OBJ} SET Z_ENT = 5, ZNOTE = 10, ZIDENTIFIER = 'IMG-DOWNLOADED' WHERE Z_PK = 30")
    assert primary.scan() == counts(stuck=5) and versions(ledger, SHARED) == before
    primary.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 30")                          # the control
    assert primary.scan() == counts(new=1, stuck=5) and "IMG-DOWNLOADED" not in [a["id"] for a in versions(ledger, SHARED)[-1][1]["attachments"]]


@pytest.mark.parametrize("change, left", [
    (f"DELETE FROM {OBJ} WHERE Z_PK = 30", {"IMG-CLOUD-MISSING": False, "DRAW-RENDERED": False}),
    (f"UPDATE {OBJ} SET ZMARKEDFORDELETION = 1 WHERE Z_PK = 30", {"IMG-DOWNLOADED": True, "IMG-CLOUD-MISSING": False, "DRAW-RENDERED": False}),
], ids=["no row", "declared"])
def test_an_attachment_that_was_removed_is_a_new_version(ledger, primary, change, left):
    primary.start()
    primary.sql(change)
    assert primary.scan() == counts(new=1, stuck=5)
    assert {a["id"]: a["marked_for_deletion"] for a in versions(ledger, SHARED)[-1][1]["attachments"]} == left


@pytest.mark.parametrize("parts", [set(), {"creator"}, {"replica_users"}, {"creator", "replica_users"}], ids=["healthy", "creator", "replica_users", "both"])
def test_an_attachment_row_with_another_number_is_no_change(ledger, primary, parts):
    """If it was one, the note would be sent, and the hints that cannot be read now would replace those the ledger has."""
    assert primary.start() == counts(new=15, stuck=5)
    before, entry, waiting = versions(ledger, SHARED), primary.mark["notes"][SHARED], 5 + bool(parts)
    db = sqlite3.connect(primary.path)
    good = {part: db.execute(f"SELECT {HINTS[part][0]} FROM {OBJ} WHERE Z_PK = 10").fetchone()[0] for part in parts}
    db.close()

    def repaired() -> None:
        for part, value in good.items():
            primary.sql(f"UPDATE {OBJ} SET {HINTS[part][0]} = ? WHERE Z_PK = 10", value)

    damage(primary, parts)
    assert primary.scan() == counts(stuck=waiting)
    row = rebuild(primary, 30)                                                  # it was the first of three rows and is the last one now
    assert row > 34 and [primary.scan() for _ in range(2)] == [counts(stuck=waiting)] * 2
    for pk in (31, 32, 33, 34):                                                 # 31 and 33 are the media of 30 and 32
        rebuild(primary, pk)
    assert [primary.scan() for _ in range(2)] == [counts(stuck=waiting)] * 2
    repaired()
    assert primary.scan() == counts(stuck=5) and versions(ledger, SHARED) == before and primary.mark["notes"][SHARED] == entry

    damage(primary, parts)                                                      # the control: something else is new, so it is sent with what is unknown
    primary.sql(f"UPDATE {OBJ} SET ZTITLE = 'Renamed' WHERE Z_PK = ?", row)
    assert [primary.scan() for _ in range(2)] == [counts(new=1, stuck=waiting), counts(stuck=waiting)]
    repaired()                                                                  # and a hint that this version does not have is one more
    assert [primary.scan() for _ in range(2)] == [counts(new=len(parts) and 1, stuck=5), counts(stuck=5)]
    (_, first), *later = versions(ledger, SHARED)
    said = lambda p: (p["creator"], p["replica_map_state"], p["possible_authors"])
    assert said(later[-1][1]) == said(first) and (said(later[0][1]) == said(first)) is not parts
    assert all({a["id"]: a["title"] for a in p["attachments"]}["IMG-DOWNLOADED"] == "Renamed" for _, p in later)


@pytest.mark.parametrize("collation, ids", [
    ("BINARY", ("b", "a", "\u00e9")), ("NOCASE", ("img", "IMG", "Img")), ("RTRIM", ("IMG  ", "IMG", "IMG "))])
def test_attachment_ids_that_only_the_column_calls_equal_keep_their_order(ledger, primary, collation, ids):
    """An id is only compared, never read. Where SQL calls two equal, the rows would decide which one is first."""
    compare_ids_by(primary, collation)
    for pk, name in zip((30, 32, 34), ids):
        primary.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = ?", name, pk)
    assert primary.start() == counts(new=15, stuck=5)
    for pk in (30, 32, 34):
        rebuild(primary, pk)
        assert primary.scan() == counts(stuck=5)
    (_, p), = versions(ledger, SHARED)
    assert [a["id"] for a in p["attachments"]] == sorted(ids)


def test_an_attachment_row_that_got_another_number_while_the_library_was_away_is_no_change(ledger, primary, elsewhere):
    """Every note is sent again then, so the record itself has to be the same, not only what the bookmark compares."""
    primary.start()
    before = held(ledger)
    rebuild(primary, 30)
    away(primary, elsewhere)
    here = held(ledger)
    assert [but_lost(primary.scan()) for _ in range(2)] == [counts(same=15, stuck=5), counts(stuck=5)] and held(ledger) == here != before


def take_id(store, pk: int, of: int) -> str:
    """This row now has the id of the other one. Returns it."""
    db = sqlite3.connect(store.path)
    (name,), = db.execute(f"SELECT ZIDENTIFIER FROM {OBJ} WHERE Z_PK = ?", (of,))
    db.close()
    store.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = ? WHERE Z_PK = ?", name, pk)
    return name


# Rows of the #40 fixture that are no note. 40 is of a kind that is registered and never read. With itself nothing is shared: the control
OTHER_KIND = pytest.mark.parametrize("of", [1, 2, 30, 31, 40, 10], ids=["account", "folder", "attachment", "media", "hashtag", "control"])


@OTHER_KIND
def test_a_row_of_another_kind_with_the_id_of_a_note_says_nothing_about_it(ledger, primary, of):
    note = take_id(primary, 10, of)
    assert [primary.start(), primary.scan()] == [counts(new=15, stuck=5), counts(stuck=5)]
    primary.mark["stuck"][note] = f"its ZIDENTIFIER is not unique (since {DAY})"         # what a run before this rule left
    for title in "BC":
        primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = ? WHERE Z_PK = 10", title)
        assert [primary.scan() for _ in range(2)] == [counts(new=1, stuck=5), counts(stuck=5)] and primary.mark["stuck"].keys() == UNREADABLE
    assert [p["title"] for _, p in versions(ledger, note)] == ["Shared Architecture Note", "B", "C"]
    primary.sql(f"DELETE FROM {OBJ} WHERE Z_PK = 10")                          # the other row is no trace of it either
    assert primary.scan() == counts(stuck=5, missing=1) and primary.mark["missing"].keys() == {note}


@pytest.mark.parametrize("change, new", [(f"DELETE FROM {OBJ} WHERE Z_PK = 30", 1), (f"UPDATE {OBJ} SET ZNOTE = 11 WHERE Z_PK = 30", 2)], ids=["removed", "moved"])
@pytest.mark.parametrize("of", [2, 10, 31, 40], ids=["folder", "its own note", "media", "hashtag"])
def test_a_row_of_another_kind_with_the_id_of_an_attachment_is_not_where_it_went(ledger, primary, of, change, new):
    """If it was, the note would wait for an attachment that is gone, and every later edit with it."""
    name = take_id(primary, 30, of)
    note = name if of == 10 else SHARED
    assert [primary.start(), primary.scan()] == [counts(new=15, stuck=5), counts(stuck=5)]
    primary.sql(change)
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'B' WHERE Z_PK = 10")
    assert [primary.scan() for _ in range(2)] == [counts(new=new, stuck=5), counts(stuck=5)]
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'C' WHERE Z_PK = 10")
    assert primary.scan() == counts(new=1, stuck=5)
    assert [(p["title"], name in [a["id"] for a in p["attachments"]]) for _, p in versions(ledger, note)] == [
        ("Shared Architecture Note", True), ("B", False), ("C", False)]


def test_one_attachment_id_in_two_notes_is_healthy(ledger, primary):
    primary.sql(f"UPDATE {OBJ} SET ZIDENTIFIER = 'PDF-MARKUP' WHERE Z_PK = 30")
    assert primary.start() == counts(new=15, stuck=5) and primary.scan() == counts(stuck=5)
    assert all("PDF-MARKUP" in [a["id"] for a in versions(ledger, i)[0][1]["attachments"]] for i in (SHARED, PARTNER))
    primary.sql(f"UPDATE {OBJ} SET ZNOTE = NULL WHERE Z_PK = 30")               # only the note that misses it waits
    primary.sql(f"UPDATE {OBJ} SET ZTITLE1 = 'Good news' WHERE Z_PK = 11")
    assert primary.scan() == counts(new=1, stuck=6) and primary.mark["stuck"].keys() == UNREADABLE | {SHARED}


# ───────────── what is opened ─────────────

class Untouched:
    """A path that ends the test when anything uses it."""

    def __fspath__(self) -> str:
        raise AssertionError("the source was used before the ledger allowed it")


@pytest.mark.parametrize("existing", [False, True], ids=["new source", "known source"])
@pytest.mark.parametrize("activity, party, decision", [(COLLECT, HERE, DENY), (RETAIN, HERE, DENY), (COLLECT, HERE, REVOKE), (ACCESS, ANY, DENY)])
def test_a_refused_source_is_not_opened(ledger, store, activity, party, decision, existing):
    note = store.note(10, "Plan", "A")
    if existing:
        store.start()
        store.write(10, "B")
    ledger.decisions[(SOURCE, activity, party)] = (decision, None)
    puts = ledger.puts
    assert waits(store, "not_authorized", UploadError, path=Untouched()).status == 403 and ledger.puts == puts
    del ledger.decisions[(SOURCE, activity, party)]
    assert (store.scan() if existing else store.start()) == counts(new=1) and texts(ledger, note) == (["A", "B"] if existing else ["A"])


def test_a_server_without_conditions_stops_the_run_before_the_store_is_opened(ledger, store):
    note = store.note(10, "Plan", "A")
    store.start()
    store.write(10, "B")
    ledger.old = True
    waits(store, "不会按条件换书签", path=Untouched())
    ledger.old = False
    assert store.scan() == counts(new=1) and texts(ledger, note) == ["A", "B"]


def test_one_copy_per_run_and_no_attachment_file(ledger, primary, monkeypatch):
    copied, copy = [], shutil.copyfile
    monkeypatch.setattr(shutil, "copyfile", lambda a, b: (copied.append(Path(a).name), copy(a, b))[1])
    media = primary.path.parent / "Accounts"
    media.chmod(0)
    try:
        assert primary.start() == counts(new=15, stuck=5) and copied == ["NoteStore.sqlite"] * 2        # the run that asks, and the one that delivers
    finally:
        media.chmod(0o755)
    assert ledger.files == set()


def test_production_does_not_depend_on_the_evaluation():
    for path in Path(apple_notes.__file__).parent.glob("*.py"):
        named = [n.module or "" if isinstance(n, ast.ImportFrom) else a.name for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                 if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
        assert not [m for m in named if m.split(".")[0] in ("evaluation", "tests", "examples")], path.name
