"""Read the local name index for learned suggestions."""
from pathlib import Path

from psycopg import Connection

from .. import dictionary
from ..pseudonym import PERSONS
from . import FACT, memory, people


def known_people(conn: Connection, words: str) -> tuple[set[str], people.Who]:
    """（认得的人名：词典（words 那个文件）里的，记着的几条里列了的；谁是谁：people.py）。"""
    entries = memory.active(conn)
    rows = [vs for kind, vs in dictionary.load(conn, Path(words)).entries if kind in PERSONS]
    names = [*(v["value"] for e in entries for v in e["values"] or () if v["type"] in PERSONS), *(v for vs in rows for v in vs)]
    return {n for n in names if len(n) > 1}, people.Who([e for e in entries if e["kind"] == FACT], rows)
