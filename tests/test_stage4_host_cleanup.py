"""Use synthetic process identities and a temporary folder only."""
from types import SimpleNamespace

import pytest

from local_helper import erase


@pytest.mark.parametrize("job,exists", [
    ("2027-04-08-143959-3421", True),
    ("2027-04-08-143959-3421", False),
    ("2027-04-08-143959", False),
    ("2027-04-08-143959-0", False),
    ("2027-04-08-143959-987654321098", False),
    ("199", False),
])
def test_cleanup_tracks_task_pid_without_examining_a_host_command(monkeypatch, job, exists):
    probes, commands = [], []
    def running(pid, signal):
        probes.append((pid,signal))
        if not exists:
            raise ProcessLookupError
    def command(*args, **kwargs):
        commands.append(1)
        return SimpleNamespace(stdout="alternate")
    monkeypatch.setattr(erase.os, "kill", running)
    monkeypatch.setattr(erase.subprocess, "run", command)
    assert erase._still_open(job) is exists
    assert probes == ([(3421,0)] if job.endswith("-3421") else [])
    assert not commands


def test_recreated_artifacts_are_removed_after_the_host_exits(env, tmp_path, monkeypatch):
    job = "2027-04-08-143959-5784"
    folder = tmp_path / "jobs"
    def run(*args, **kwargs):
        return SimpleNamespace(stdout="alternate")
    monkeypatch.setattr(erase.subprocess, "run", run)
    active = [True]
    def probe(pid, signal):
        assert (pid,signal) == (5784,0)
        if not active:
            raise ProcessLookupError
    monkeypatch.setattr(erase.os, "kill", probe)
    with env.pool.connection() as conn:
        with conn.transaction():
            conn.execute("INSERT INTO errand_folders(errand_id) VALUES(%s)", (job,))
        for opened in (True,False):
            if not opened:
                active.clear()
            path = folder / job
            path.mkdir(parents=True)
            (path / "synthetic").write_text("fixture")
            gone, errors = erase.drop_errands(conn, folder)
            assert gone == [str(path)] and not path.exists() and not errors
            with conn.transaction():
                remains = conn.execute("SELECT 1 FROM errand_folders WHERE errand_id=%s",(job,)).fetchone()
                assert bool(remains) is opened
