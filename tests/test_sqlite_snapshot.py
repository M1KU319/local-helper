"""collectors/sqlite_snapshot.py: the one copy that collectors read instead of another program's database. All databases are invented."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

from collectors.sqlite_snapshot import UNREADABLE, SchemaDriftError, columns, snapshot


@pytest.fixture()
def path(tmp_path, monkeypatch) -> Path:
    """A database with one row, alone in its folder. Copies are made in a folder of their own."""
    (tmp_path / "copies").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "copies"))
    (tmp_path / "source").mkdir()
    insert(tmp_path / "source" / "store", "one", first=True)
    return tmp_path / "source" / "store"


def insert(path: Path, *values, first: bool = False) -> None:
    db = sqlite3.connect(path)
    with db:
        if first:
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x)")
        db.executemany("INSERT INTO t (x) VALUES (?)", [(v,) for v in values])
    db.close()


def rows(path: Path) -> list:
    with snapshot(path) as db:
        return [r["x"] for r in db.execute("SELECT x FROM t ORDER BY id")]


def files(path: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in path.parent.iterdir()}


def copies() -> list[Path]:
    return list(Path(tempfile.gettempdir()).iterdir())


def test_a_locked_database_with_a_wal_is_read_whole_and_left_alone(path):
    db = sqlite3.connect(path, isolation_level=None)
    for pragma in ("journal_mode=WAL", "wal_autocheckpoint=0", "locking_mode=EXCLUSIVE"):
        db.execute(f"PRAGMA {pragma}")
    db.execute("INSERT INTO t (x) VALUES ('in the wal')")
    before = files(path)
    assert "store-wal" in before and rows(path) == ["one", "in the wal"]
    assert files(path) == before and copies() == []                     # nothing beside the original, and no copy left
    db.close()


def test_a_transaction_that_was_cut_off_is_rolled_back_in_the_copy(path, tmp_path):
    """A hot journal: the program died after some pages of the change reached the file."""
    insert(path, *["whole" * 500] * 100)
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA cache_size = 1")                                 # the pages go to the file before the commit
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE t SET x = replace(x, 'whole', 'wrong')")
    died = tmp_path / "died"
    died.mkdir()
    for f in path.parent.iterdir():
        shutil.copyfile(f, died / f.name)
    db.execute("ROLLBACK")
    db.close()
    before = files(died / "store")
    assert before["store-journal"] and b"wrong" in before["store"]      # the file alone holds a part of the change
    assert rows(died / "store") == ["one"] + ["whole" * 500] * 100 and files(died / "store") == before


def test_one_with_is_one_moment(path):
    with snapshot(path) as db:
        insert(path, "later")
        assert db.execute("SELECT count(*) FROM t").fetchone()[0] == 1
    assert rows(path) == ["one", "later"]


@pytest.mark.parametrize("times", [1, 3])
def test_a_database_that_changes_during_the_copy_is_copied_again_or_refused(path, monkeypatch, times):
    left, copy = [times], shutil.copyfile

    def changing(a, b):
        copy(a, b)
        if left[0]:
            left[0] -= 1
            insert(path, "x" * 5000)

    monkeypatch.setattr(shutil, "copyfile", changing)
    if times == 1:
        assert len(rows(path)) == 2
    else:
        with pytest.raises(OSError, match="changed while it was copied"):
            rows(path)
    assert copies() == []


def test_the_storage_classes_stay_apart(path):
    db = sqlite3.connect(path)
    with db:
        db.execute("DELETE FROM t")
        db.execute("INSERT INTO t (x) VALUES (NULL), (1), (1.5), ('a'), (x'61'), (CAST(x'61ff' AS TEXT)), (x'61ff'), ('a' || char(0))")
    db.close()
    assert [(type(x), x) for x in rows(path)] == [(type(x), x) for x in (None, 1, 1.5, "a", b"a", "a\udcff", b"a\xff", "a\0")]


def test_what_cannot_be_read_is_an_error_and_not_an_empty_database(path):
    (path.parent / "text").write_text("not a database" * 100)
    for bad in (path.parent / "nowhere", path.parent, path.parent / "text"):
        with pytest.raises(UNREADABLE):
            rows(bad)
    with snapshot(path) as db:
        assert columns(db, "t", "id") == {"id", "x"} and columns(db, "absent") == set()
        with pytest.raises(SchemaDriftError, match="t has no y, z"):
            columns(db, "t", "z", "x", "y")
    assert not (path.parent / "nowhere").exists() and copies() == []
