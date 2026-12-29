"""One private copy of another program's SQLite database, read instead of the original.

  with snapshot(path) as db: ...

The caller asks the ledger first if the source may be collected (client.saved_bookmark): the copy holds everything the database holds.

What is read: a regular file by its only name, with its -wal or -journal, if there is one, beside it under that name. The folder may be reached through
a link. A link to the file or a second name (hard link) is refused: what was committed last, or what undoes an unfinished change, is beside the name
the other program uses, and which name that is cannot be told. A file that was copied or moved away without them cannot be noticed: name the original."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class SchemaDriftError(ValueError):
    """The database does not have the tables or columns the reader was written for."""


class IdentityAmbiguityError(ValueError):
    """It is not certain which profile, account, library or item this is."""


UNREADABLE = (OSError, sqlite3.Error, SchemaDriftError, IdentityAmbiguityError)     # nothing is known about the whole database: it is not an empty one


@contextmanager
def snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    """A private copy of the database with its -wal or -journal: readable under an exclusive lock, and nothing is written beside the original.
    Everything read inside one `with` is of one moment. The copy is gone after it."""
    files = [path, Path(f"{path}-wal"), Path(f"{path}-journal")]

    def stamps() -> list:
        """Of the files that are there. Refuses what `snapshot` does not read, before a byte of it is copied."""
        found = [(f, f.lstat()) for f in files if f == path or os.path.lexists(f)]         # no database: FileNotFoundError
        if not all(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 for _, s in found):
            raise OSError("the database, or the -wal or -journal beside it, is a link, has a second name (hard link) or is not a regular file")
        return [(s.st_ino, s.st_size, s.st_mtime_ns) for _, s in found]

    with tempfile.TemporaryDirectory(prefix="lh-snapshot-") as tmp:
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
            # TEXT is always str and only a BLOB is bytes. Bytes that are not UTF-8 become lone surrogates: distinct, and refused by delivery.unchanged
            db.row_factory, db.text_factory = sqlite3.Row, lambda raw: raw.decode("utf-8", "surrogateescape")
            yield db
        finally:
            db.close()


def columns(db: sqlite3.Connection, table: str, *needed: str) -> set[str]:
    have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
    if missing := sorted(set(needed) - have):
        raise SchemaDriftError(f"{table} has no {', '.join(missing)}")
    return have
