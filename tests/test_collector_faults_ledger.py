"""The tests of tests/test_collector_faults.py against the real service and a test database (LOCAL_HELPER_TEST_DSN).

Only `world` is another one: the requests go through the real API, a failed batch is rolled back by PostgreSQL, and items and bookmark are read from the tables.
The one test that is about the storage in memory is left out: here it would say nothing about the service."""

from __future__ import annotations

from contextlib import contextmanager

import httpx
import pytest
from test_collector_contract import decide, kept, rows
from test_collector_faults import *  # noqa: F403  the tests and what they need, except `world`

from local_helper import auth, ingest
from local_helper.authorization import ALLOW, DENY, HERE, RETAIN

del test_the_storage_in_memory_follows_the_version_rules  # noqa: F821


class Service:
    def __init__(self, env, monkeypatch) -> None:
        self.env, self.monkeypatch, self.transport = env, monkeypatch, httpx.MockTransport(self.answer)
        self.tokens: dict[str, str] = {}

    def answer(self, request: httpx.Request) -> httpx.Response:
        """The real API. Its test client has response types of its own, so the answer is handed over by value. A collector carries the name of its device,
        as in memory, and gets the real token of that device here: its fingerprints stay comparable, and no traceback of a collector can print a token."""
        headers = httpx.Headers(request.headers)                                   # not a dict: this type hides the token when it is printed
        headers["authorization"] = f"Bearer {self.token(headers['authorization'].removeprefix('Bearer '))}"
        r = self.env.http.request(request.method, request.url.path, content=request.content, headers=headers)
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers["content-type"]})

    def token(self, name: str) -> str:
        """Each device is paired once in a test."""
        if name not in self.tokens:
            with self.env.pool.connection() as conn, conn.transaction():
                self.tokens[name] = auth.create_token(conn, auth.create_device(conn, name, "test"), ["write"])
        return self.tokens[name]

    def versions(self, source: str) -> list[tuple[str, bool, dict]]:
        return [(r["ext_id"], r["gone"], r["payload"]) for r in rows(self.env, source)]

    def cursor(self, source: str) -> dict:
        return (kept(self.env, source) or {}).get("cursor") or {}

    def confirm(self, *ask: str, outside: tuple = ()) -> None:
        with self.env.pool.connection() as conn:
            ingest.confirm(conn, *ask, outside)

    @contextmanager
    def failing(self):
        def broken(*_a) -> str:
            raise OSError("the disk is full")
        with self.monkeypatch.context() as m:
            m.setattr(ingest, "_seal", broken)                                     # the last step: records and bookmark are already written
            yield

    def allow(self, source: str, yes: bool) -> None:
        decide(self.env, source, RETAIN, HERE, ALLOW if yes else DENY)


@pytest.fixture()
def world(env, monkeypatch) -> Service:
    return Service(env, monkeypatch)
