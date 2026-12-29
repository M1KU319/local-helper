"""collectors/git_history.py without a database. Every repository is invented and made by the test in its own temporary folder.

Real: git, the collector, streams.py, the client, the batch parser, the version rules. Faked: storage, in memory (Ledger in test_stream_identity.py).
What a repository holds is taken from git itself or worked out by hand here, never from the collector.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_git_history.py"""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx
import pytest
from test_stream_identity import DAY, Ledger, clear, counts

from collectors import git_history, streams
from collectors.drain import NotNow
from collectors.git_history import sync
from collectors.streams import Pending
from local_helper import query
from local_helper.authorization import COLLECT, DENY, HERE, RETAIN
from local_helper.client import UploadError

SOURCE, T = "mac:git:example", 1796810400           # T in seconds, as git counts
NOW = (T + 10**6) * 1000
ROOT = Path(__file__).resolve().parents[1]


def test_the_code_under_test_is_this_working_copy():
    assert Path(git_history.__file__).is_relative_to(ROOT) and Path(streams.__file__).is_relative_to(ROOT)


# ───────────── invented repositories ─────────────

class Repo:
    """A repository of its own with a fixed author and clock. No configuration of this Mac is read."""

    def __init__(self, path: Path, *init: str, clone: str | None = None):
        self.path, self.dir, self.clock = path, path / ".git", T
        assert not path.exists()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(path.parent), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_AUTHOR_NAME": "Ada Example", "GIT_AUTHOR_EMAIL": "ada@example.invalid",
                    "GIT_COMMITTER_NAME": "Ben Example", "GIT_COMMITTER_EMAIL": "ben@example.invalid"}
        path.mkdir()
        self.git(*(["clone", "-q", *init, clone, "."] if clone else ["init", "-q", "-b", "main", *init]))
        for key, value in (("core.fsync", "none"), ("gc.auto", "0"), ("maintenance.auto", "false"), ("uploadpack.allowFilter", "true")):
            self.git("config", key, value)

    def git(self, *args: str, given: bytes = b"", **env: str) -> str:
        done = subprocess.run(["git", *args], cwd=self.path, env=self.env | env, input=given, capture_output=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.decode("utf-8", "surrogateescape").strip()

    def commit(self, text: str, files: dict[str, str | None] | None = None, *args: str, zone: str = "+0000") -> str:
        """Writes the files (None: removes it) and commits. One minute later each time."""
        for name, content in (files or {}).items():
            if content is None:
                (self.path / name).unlink()
            else:
                (self.path / name).write_text(content)
        self.git("add", "-A")
        self.clock += 60
        self.git("commit", "-q", "--allow-empty", "-m", text, *args, GIT_AUTHOR_DATE=f"@{self.clock} {zone}", GIT_COMMITTER_DATE=f"@{self.clock} {zone}")
        return self.git("rev-parse", "HEAD")

    def raw(self, *lines: bytes, message: bytes = b"m\n") -> str:
        """A commit object written byte by byte. Its id is worked out here."""
        raw = b"\n".join(lines) + b"\n\n" + message
        oid = hashlib.sha1(b"commit %d\0" % len(raw) + raw).hexdigest()
        assert self.git("hash-object", "-t", "commit", "-w", "--literally", "--stdin", given=raw) == oid
        return oid

    def prune(self) -> None:
        self.git("reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
        self.git("gc", "-q", "--prune=now")

    def loose(self, oid: str) -> Path:
        return self.dir / "objects" / oid[:2] / oid[2:]


@pytest.fixture()
def repo(tmp_path) -> Repo:
    return Repo(tmp_path / "repo")


@pytest.fixture()
def ledger() -> Ledger:
    return Ledger()


def run(ledger: Ledger, repo: Repo | Path, token: str = "device-a", now: int = NOW) -> dict:
    """One run. The owner confirms the new source, or the new device, when asked."""
    client, path = ledger.client(token), str(repo.path if isinstance(repo, Repo) else repo)
    try:
        return sync(client, SOURCE, path, now, DAY)
    except Pending as e:
        assert e.ask and e.ask[2] in ("new-source", "new-stream", "device")
        ledger.confirm(*e.ask)
        return sync(client, SOURCE, path, now, DAY)


def versions(ledger: Ledger, kind: str) -> dict[str, list[dict]]:
    """Every version of every item of a kind, by the id after the colon."""
    return {x.split(":")[1]: [p for _, p in rows] for (s, k, x), rows in ledger.rows.items() if s == SOURCE and k == kind and rows}


def commits(ledger: Ledger) -> dict[str, dict]:
    """The commits. Each has exactly one version."""
    found = versions(ledger, "git.commit")
    assert all(len(v) == 1 for v in found.values())
    return {oid: v[0] for oid, v in found.items()}


def seen(ledger: Ledger) -> dict:
    """The newest observation of the references, with the references by name."""
    found = versions(ledger, "git.refs")
    assert list(found) == ["refs"]
    last = found["refs"][-1]
    return {**last, "refs": {r["name"]: {k: v for k, v in r.items() if k != "name"} for r in last["refs"]}}


def entry(ledger: Ledger) -> dict:
    return ledger.cursors[SOURCE]["history"]


def everything(path: Path) -> dict:
    """Every file, folder and link below path: kind, mode, size, time of the last change, content."""
    out = {}
    for p in sorted(path.rglob("*")):
        s = p.lstat()
        out[str(p)] = (s.st_mode, s.st_size, s.st_mtime_ns, s.st_ino, os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
    return out


def stops(ledger: Ledger, repo: Repo | Path, why: str) -> None:
    """The run ends with this reason. No record is stored and only `down` changes in the bookmark."""
    before, rows = json.loads(json.dumps(ledger.cursors)), {k: len(v) for k, v in ledger.rows.items()}
    with pytest.raises(NotNow, match=why):
        run(ledger, repo)
    after = json.loads(json.dumps(ledger.cursors))
    if before.get(SOURCE, {}).get("history"):
        down = after[SOURCE]["history"].pop("down")
        before[SOURCE]["history"].pop("down", None)
        assert down["day"] == DAY and why in down["why"] and any(why in line for line in query.bookmark(ledger.cursors[SOURCE])[0])
    else:
        after, before = after.get(SOURCE, {}).get("history", {}), {}
        after.pop("confirmed_by_owner", None)
    assert after == before and {k: len(v) for k, v in ledger.rows.items()} == rows


# ───────────── what one commit holds ─────────────

def test_identity_parents_people_and_times_are_exact(ledger, repo):
    root = repo.commit("one\n\nbody", {"a": "1\n"}, zone="+0530")
    sides = []
    for name in ("s1", "s2"):
        repo.git("checkout", "-q", "-b", name, root)
        sides.append(repo.commit(name, {name: name}))
    tree = repo.git("rev-parse", f"{sides[0]}^{{tree}}")
    merge = repo.git("commit-tree", tree, "-p", sides[1], "-p", root, "-p", sides[0], "-m", "three", GIT_AUTHOR_NAME="Zoë 样例",
                     GIT_AUTHOR_DATE=f"@{T + 5} -0330", GIT_COMMITTER_DATE=f"@{T + 9000} +0800")
    repo.git("branch", "-f", "main", merge)

    assert run(ledger, repo) == {"new": 5, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    got = commits(ledger)
    assert set(got) == {root, *sides, merge} == set(repo.git("rev-list", "--all").split())
    m = got[merge]
    assert (m["oid"], m["tree"], m["parents"], m["files_against"], m["text"]) == (merge, tree, [sides[1], root, sides[0]], sides[1], "three\n")
    assert m["author"] == {"name": "Zoë 样例", "email": "ada@example.invalid", "time_ms": (T + 5) * 1000, "zone": "-0330"}
    assert m["committer"] == {"name": "Ben Example", "email": "ben@example.invalid", "time_ms": (T + 9000) * 1000, "zone": "+0800"}
    assert got[root]["parents"] == [] and got[root]["files_against"] is None and got[root]["text"] == "one\n\nbody\n"
    assert not any("shallow" in c for c in got.values())


def test_the_record_carries_the_zone_the_observation_time_and_the_original(ledger, repo):
    sent = []
    ledger.store, keep = lambda r: sent.append(r) or keep(r), ledger.store
    root = repo.commit("one", {"a": "1\n"}, zone="-0330")
    run(ledger, repo)
    commit, refs = sent
    assert (commit["t_event"].timestamp(), commit["tz_offset_min"], commit["t_captured"].timestamp()) == (T + 60, -210, NOW / 1000)
    assert refs["t_event"] == refs["t_captured"] == commit["t_captured"] and commit["source"] == refs["source"] == SOURCE
    raw = subprocess.run(["git", "cat-file", "commit", root], cwd=repo.path, env=repo.env, capture_output=True).stdout
    assert [b["sha256"] for b in commit["blobs"]] == [hashlib.sha256(raw).hexdigest()] and ledger.files == {hashlib.sha256(raw).hexdigest()}


def test_a_commit_under_several_references_is_one_record(ledger, repo):
    one, two = repo.commit("one"), repo.commit("two")
    for name in ("b1", "b2"):
        repo.git("branch", name)
    repo.git("tag", "light")
    repo.git("tag", "-a", "noted", "-m", "tag", GIT_COMMITTER_DATE=f"@{T} +0000")
    repo.git("tag", "-a", "twice", "-m", "tag of a tag", "noted", GIT_COMMITTER_DATE=f"@{T} +0000")
    repo.git("update-ref", "refs/remotes/origin/main", one)
    repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    assert run(ledger, repo)["new"] == 3 and set(commits(ledger)) == {one, two}
    refs, at = seen(ledger)["refs"], {"oid": two, "type": "commit", "commit": two}
    assert refs == {"HEAD": {**at, "symref": "refs/heads/main"}, "refs/heads/main": at, "refs/heads/b1": at, "refs/heads/b2": at, "refs/tags/light": at,
                    "refs/tags/noted": {**at, "oid": repo.git("rev-parse", "noted")}, "refs/tags/twice": {**at, "oid": repo.git("rev-parse", "twice")},
                    "refs/remotes/origin/main": {"oid": one, "type": "commit", "commit": one},
                    "refs/remotes/origin/HEAD": {"oid": one, "type": "commit", "commit": one, "symref": "refs/remotes/origin/main"}}
    assert seen(ledger)["compared"] is False                    # the first look says nothing about earlier moves


def test_renamed_paths_are_told_from_added_and_deleted_ones(ledger, repo):
    text = "".join(f"line {i}\n" for i in range(100))
    blob = lambda of: hashlib.sha1(b"blob %d\0" % len(of) + of.encode()).hexdigest()
    root = repo.commit("root", {"exact": text, "edited": text.replace("line", "row"), "gone": "x\n", "run": "#!\n"})
    (repo.path / "run").chmod(0o755)
    moved = repo.commit("moved", {"exact": None, "exact 2": text, "edited": None, "edited 2": text.replace("line", "row") + "more\n", "gone": None, "other": "y\n"})
    run(ledger, repo)
    got = commits(ledger)
    assert {(f["status"], f["path"], f["blob"]) for f in got[root]["files"]} == {("A", "edited", blob(text.replace("line", "row"))), ("A", "exact", blob(text)),
                                                                                  ("A", "gone", blob("x\n")), ("A", "run", blob("#!\n"))}
    files = {f["path"]: f for f in got[moved]["files"]}
    assert files["exact 2"] == {"status": "R", "similarity": 100, "old_path": "exact", "path": "exact 2", "old_mode": "100644", "mode": "100644",
                                "old_blob": blob(text), "blob": blob(text)}
    assert (files["edited 2"]["status"], files["edited 2"]["old_path"]) == ("R", "edited") and 50 <= files["edited 2"]["similarity"] < 100
    assert files["gone"] == {"status": "D", "path": "gone", "old_mode": "100644", "old_blob": blob("x\n")}
    assert files["other"] == {"status": "A", "path": "other", "mode": "100644", "blob": blob("y\n")}
    assert (files["run"]["status"], files["run"]["old_mode"], files["run"]["mode"]) == ("M", "100644", "100755") and len(files) == 5


def test_names_that_are_hard_to_print(ledger, repo):
    empty = repo.git("hash-object", "-w", "--stdin")
    paths = [b":100644 tab\tnew\nline \"q\"", "样例".encode(), b"\xff", b"\xfe"]
    tree = repo.git("mktree", "-z", given=b"".join(b"100644 blob " + empty.encode() + b"\t" + p + b"\0" for p in sorted(paths)))
    oid = repo.git("commit-tree", tree, "-m", "names", GIT_AUTHOR_DATE=f"@{T} +0000", GIT_COMMITTER_DATE=f"@{T} +0000")
    (repo.dir / "packed-refs").write_bytes(oid.encode() + b" refs/heads/\xff\n")
    run(ledger, repo)
    assert [(f["path"], f.get("path_hex")) for f in commits(ledger)[oid]["files"]] == [
        (":100644 tab\tnew\nline \"q\"", None), ("样例", None), ("\ufffd", "fe"), ("\ufffd", "ff")]
    assert seen(ledger)["refs"]["refs/heads/\ufffd"]["name_hex"] == b"refs/heads/\xff".hex()


def test_commits_written_by_other_programs(ledger, repo):
    """Another encoding, a signature with lines that look like headers, broken and impossible times, text the ledger cannot store."""
    tree = b"tree " + repo.git("mktree").encode()
    who = b"A <a@example.invalid> "
    t = b"%d +0000" % T
    odd = {
        "gbk": repo.raw(tree, b"author \xd1\xf9 <a@example.invalid> " + t, b"committer " + who + t, b"encoding GBK", message=b"\xd1\xf9\xc0\xfd\n"),
        "signed": repo.raw(tree, b"author " + who + t, b"committer " + who + t, b"gpgsig -----BEGIN", b" parent " + b"1" * 40, b" -----END"),
        "no codec": repo.raw(tree, b"author " + who + t, b"committer " + who + t, b"encoding no-such", message=b"\xff\0ok\n"),
        "no time": repo.raw(tree, b"author nobody", b"committer nobody"),
        "too far": repo.raw(tree, b"author " + who + t, b"committer " + who + b"99999999999999 +0000"),
        "zone": repo.raw(tree, b"author " + who + t, b"committer " + who + b"%d +051800" % T),
        "1970": repo.raw(tree, b"author " + who + t, b"committer " + who + b"0 -0000"),
    }
    for i, oid in enumerate(odd.values()):
        (repo.dir / "refs/heads" / f"odd{i}").write_text(oid + "\n")
    sent = {}
    ledger.store, keep = lambda r: sent.setdefault(r["payload"].get("oid"), r) and keep(r), ledger.store
    assert run(ledger, repo) == {"new": 8, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    got = {name: sent[oid]["payload"] for name, oid in odd.items()}
    assert (got["gbk"]["author"]["name"], got["gbk"]["text"]) == ("样", "样例\n")
    assert got["signed"]["parents"] == [] and got["no codec"]["text"] == "\ufffdok\n"
    assert got["no time"]["time_from"] == got["too far"]["time_from"] == "unknown" and "time_from" not in got["1970"]
    assert {name: (sent[oid]["t_event"].timestamp(), sent[oid]["tz_offset_min"]) for name, oid in odd.items() if name not in ("gbk", "signed", "no codec")} == {
        "no time": (0, None), "too far": (0, None), "zone": (T, None), "1970": (0, 0)}
    assert got["zone"]["committer"]["zone"] == "+051800" and got["1970"]["committer"]["zone"] == "-0000"
    assert got["too far"]["committer"]["time_ms"] == 99999999999999000


@pytest.mark.parametrize("files, name, kept", [(3000, 200, git_history.KEEP), (900, 1500, 100)], ids=["many files", "fewer files, long names"])
def test_a_commit_too_large_for_one_record_says_what_was_cut(ledger, repo, files, name, kept):
    blob = repo.git("hash-object", "-w", "--stdin")
    tree = repo.git("mktree", given="".join(f"100644 blob {blob}\t{i:04}{'x' * name}\n" for i in range(files)).encode())
    oid = repo.git("commit-tree", tree, "-F", "-", given=b"y" * 5000, GIT_AUTHOR_DATE=f"@{T} +0000", GIT_COMMITTER_DATE=f"@{T} +0000")
    repo.git("update-ref", "refs/heads/main", oid)
    assert run(ledger, repo)["stuck"] == 0
    got = commits(ledger)[oid]
    assert got["cut"] == {"files": files, "text": 5000} and len(got["files"]) == len(got["text"]) == kept


def _ids(n: int) -> list[str]:
    """Invented object ids, in no order."""
    return [hashlib.sha1(b"%d" % i).hexdigest() for i in range(n)]


def _wide(repo: Repo, parents: list[str], message: bytes) -> tuple[str, str]:
    """A commit with these parents at a shallow boundary, so they need not exist, and a commit after it."""
    tree, who = b"tree " + repo.git("mktree").encode(), b"A <a@example.invalid> %d +0000" % T
    wide = repo.raw(tree, *(b"parent " + p.encode() for p in parents), b"author " + who, b"committer " + who, message=message)
    (repo.dir / "shallow").write_text(wide + "\n")
    repo.git("update-ref", "refs/heads/main", wide)
    return wide, repo.commit("after")


def test_every_parent_is_kept_in_order_when_the_text_is_cut(ledger, repo):
    parents = _ids(1001)
    wide, after = _wide(repo, parents, b"y" * 600_000)
    assert run(ledger, repo) == {"new": 3, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    got = commits(ledger)[wide]
    assert got["parents"] == parents and got["cut"] == {"text": 600_000} and got["text"] == "y" * git_history.KEEP
    raw = subprocess.run(["git", "cat-file", "commit", wide], cwd=repo.path, env=repo.env, capture_output=True).stdout
    assert len(raw) > 600_000 and hashlib.sha256(raw).hexdigest() in ledger.files               # the whole of it is in the file
    assert commits(ledger)[after]["parents"] == [wide]


def test_a_commit_whose_parents_do_not_fit_is_set_aside(ledger, repo):
    """13,000 parents are more than 512 KiB. No record claims fewer; the commit is named in `stuck`, and the one after it is delivered."""
    wide, after = _wide(repo, _ids(13_000), b"m\n")
    for new in (2, 0):
        assert run(ledger, repo) == {"new": new, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
        assert set(commits(ledger)) == {after} and list(entry(ledger)["stuck"]) == [wide] and "放不下" in entry(ledger)["stuck"][wide]


def test_only_details_of_an_observation_are_cut():
    seen = {"refs": [{"name": f"refs/heads/{i}", "oid": x, "type": "commit", "commit": x} for i, x in enumerate(_ids(1200))], "shallow": _ids(1200),
            "undetermined": _ids(20_000), "removed": [{"commit": x} for x in _ids(5)], "disappeared": _ids(1500), "compared": True}
    assert git_history._fit(seen) == {**seen, "undetermined": _ids(1000), "disappeared": _ids(1000), "cut": {"undetermined": 20_000, "disappeared": 1500}}
    small = {**seen, "undetermined": []}
    assert git_history._fit(small) == small


def test_references_that_do_not_fit_are_not_reported_in_part(ledger, repo):
    """The branch that was rewritten could be among those left out. Commits go on, the observation waits, and the comparison is made up for later."""
    a, b = repo.commit("a"), repo.commit("b")
    run(ledger, repo)
    repo.git("reset", "-q", "--hard", a)
    (repo.dir / "packed-refs").write_text("".join(f"{a} refs/x/{i:04}\n" for i in range(5000)))
    for day in (DAY, "2026-12-10"):
        new = repo.commit(day)
        with pytest.raises(NotNow, match="放不下"):
            sync(ledger.client(), SOURCE, str(repo.path), NOW, day)
        assert new in commits(ledger) and len(versions(ledger, "git.refs")["refs"]) == 1
        assert entry(ledger)["down"]["day"] == DAY and any("放不下" in line for line in query.bookmark(ledger.cursors[SOURCE])[0])
    (repo.dir / "packed-refs").unlink()
    run(ledger, repo)
    main = seen(ledger)["refs"]["refs/heads/main"]
    assert (main["change"], main["from"], seen(ledger)["unreachable"]) == ("rewritten", b, [b]) and "down" not in entry(ledger)


def test_a_commit_git_does_not_compare_completely_is_set_aside(ledger, repo):
    """More than 1000 deleted and 1000 added paths: git warns that it did not look for renames. The warning counts, the other commits go on."""
    root = repo.commit("root")
    ids, last = [], root
    for name in "ab":                                           # b replaces every path of a
        blob = repo.git("hash-object", "-w", "--stdin", given=name.encode() * 100)
        tree = repo.git("mktree", given="".join(f"100644 blob {blob}\t{name}{i:04}\n" for i in range(1001)).encode())
        last = repo.git("commit-tree", tree, "-p", last, "-m", name, GIT_AUTHOR_DATE=f"@{T} +0000", GIT_COMMITTER_DATE=f"@{T} +0000")
        ids.append(last)
    repo.git("update-ref", "refs/heads/main", last)
    assert run(ledger, repo)["stuck"] == 1 and set(commits(ledger)) == {root, ids[0]}
    assert list(entry(ledger)["stuck"]) == [ids[1]] and "上限" in entry(ledger)["stuck"][ids[1]]


@pytest.mark.parametrize("init", [["--object-format=sha256"], ["--ref-format=reftable"]])
def test_other_repository_formats(ledger, tmp_path, init):
    repo = Repo(tmp_path / "repo", *init)
    one, two = repo.commit("one", {"a": "1"}), repo.commit("two", {"a": "2"})
    run(ledger, repo)
    assert set(commits(ledger)) == {one, two} and commits(ledger)[two]["parents"] == [one] and seen(ledger)["refs"]["refs/heads/main"]["commit"] == two
    three = repo.commit("three")
    assert counts(run(ledger, repo)) == (2, 0, 0) and seen(ledger)["refs"]["refs/heads/main"]["change"] == "forward" and three in commits(ledger)


# ───────────── update, replay, interruption ─────────────

def test_a_run_sends_only_what_is_new(ledger, repo):
    one = repo.commit("one")
    run(ledger, repo)
    assert run(ledger, repo) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert entry(ledger)["scan_ms"] == NOW + 1                                      # an empty scan leaves its time, also if the clock stands still
    two = repo.commit("two")
    assert counts(run(ledger, repo)) == (2, 0, 0) and set(commits(ledger)) == {one, two}
    now = seen(ledger)
    assert now["compared"] is True and (now["removed"], now["disappeared"], now["unreachable"]) == ([], [], [])
    assert now["refs"]["refs/heads/main"] == {"oid": two, "type": "commit", "commit": two, "change": "forward", "from": one}
    assert "change" not in now["refs"]["HEAD"]


def test_packing_the_repository_changes_nothing(ledger, repo):
    for i in range(3):
        repo.commit(f"c{i}", {"a": str(i)})
    run(ledger, repo)
    repo.git("pack-refs", "--all")
    repo.git("gc", "-q", "--prune=now")
    repo.git("commit-graph", "write", "--reachable")
    assert counts(run(ledger, repo)) == (0, 0, 0)


@pytest.mark.parametrize("field", ["unreachable", "undetermined"])
def test_the_order_in_which_git_walks_is_no_change(ledger, repo, monkeypatch, field):
    """Five children of one commit with the same time: git may list them in any order. The same members are one observation, also when it is cut."""
    base, children = repo.commit("base"), []
    for i in range(5):
        repo.git("checkout", "-q", "-b", f"b{i}", base)
        repo.clock = T + 60
        children.append(repo.commit(f"child {i}"))
    if field == "undetermined":
        (repo.dir / "shallow").write_text(base + "\n")
    run(ledger, repo)
    before = json.dumps(ledger.cursors)
    for i in range(5):
        repo.git("update-ref", f"refs/heads/b{i}", base)
    real, turn = git_history.Repository.commits, 0

    def turned(*args):
        got = real(*args)
        return got[turn:] + got[:turn]
    monkeypatch.setattr(git_history.Repository, "commits", turned)
    for turn in range(5):
        assert counts(run(ledger, repo)) == (int(turn == 0), 0, 0)
    assert seen(ledger)[field] == sorted(children) and set(commits(ledger)) == {base, *children}

    monkeypatch.setattr(git_history, "KEEP", 2)
    monkeypatch.setattr(git_history, "MAX_PAYLOAD_BYTES", git_history.payload_bytes(versions(ledger, "git.refs")["refs"][-1]) - 1)
    for turn in range(5):
        ledger.cursors = json.loads(before)
        assert counts(run(ledger, repo)) == ((1, 0, 0) if turn == 0 else (0, 1, 0))
        assert seen(ledger)[field] == sorted(children)[:2] and seen(ledger)["cut"] == {field: 5}


def test_a_replay_from_the_start_adds_no_commit(ledger, repo):
    for i in range(5):
        repo.commit(f"c{i}", {"a": str(i)})
    run(ledger, repo)
    rows = commits(ledger)
    clear(ledger.client(), SOURCE)
    assert counts(run(ledger, repo, now=NOW + 5000)) == (1, 5, 0) and commits(ledger) == rows             # the references were seen at another time
    assert [v["refs"] for v in versions(ledger, "git.refs")["refs"]] == [versions(ledger, "git.refs")["refs"][0]["refs"]] * 2


@pytest.mark.parametrize("stored", [False, True], ids=["before it is stored", "after it is stored, the answer is lost"])
def test_interrupted_at_every_batch(tmp_path, monkeypatch, stored):
    """Two branches and a merge, two commits per batch. One branch was written with a clock far behind, so its commits look older than those they follow.
    The run ends at the n-th batch, the next one continues."""
    monkeypatch.setattr(git_history, "PAGE", 2)
    repo = Repo(tmp_path / "repo")
    for i in range(3):
        repo.commit(f"m{i}", {"a": str(i)})
    repo.git("checkout", "-q", "-b", "side", "HEAD~1")
    repo.clock -= 10**7
    for i in range(3):
        repo.commit(f"s{i}", {"b": str(i)})
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "side", GIT_AUTHOR_DATE=f"@{T + 900} +0000", GIT_COMMITTER_DATE=f"@{T + 900} +0000")
    whole = Ledger()
    run(whole, repo)
    batches = whole.puts
    assert batches == 5 and set(commits(whole)) == set(repo.git("rev-list", "--all").split())           # 7 commits in 4 batches, then the references

    for n in range(batches):
        ledger, real, left = Ledger(), Ledger.accept, [n]

        def accept(raw, device):
            left[0] -= 1
            if left[0] == -1:
                if stored:
                    real(ledger, raw, device)
                raise httpx.ReadTimeout("gone")
            return real(ledger, raw, device)
        ledger.accept = accept
        with pytest.raises(httpx.ReadTimeout):
            run(ledger, repo)
        kept = len(versions(ledger, "git.commit"))
        assert kept == min(7, 2 * (n + stored))
        again = run(ledger, repo, now=NOW + 99)
        assert (again["new"], again["same"]) == (7 - kept + (not stored or n < batches - 1), 0)          # nothing is read twice
        assert commits(ledger) == commits(whole) and versions(ledger, "git.refs") == versions(whole, "git.refs")


def test_a_branch_that_goes_between_two_halves_of_a_backfill_is_still_unreachable(ledger, repo, monkeypatch):
    monkeypatch.setattr(git_history, "PAGE", 1)
    one = repo.commit("one")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit("side")
    ledger.confirm(SOURCE, "history", *_question(ledger, repo))
    real, puts = Ledger.accept, []

    def accept(raw, device):
        puts.append(1)
        if len(puts) == 3:
            raise httpx.ReadTimeout("gone")
        return real(ledger, raw, device)
    ledger.accept = accept
    with pytest.raises(httpx.ReadTimeout):
        sync(ledger.client(), SOURCE, str(repo.path), NOW, DAY)
    assert set(commits(ledger)) == {one, side}
    repo.git("checkout", "-q", "main")
    repo.git("branch", "-D", "side")
    run(ledger, repo)
    assert seen(ledger)["unreachable"] == [side] and set(commits(ledger)) == {one, side}


def _question(ledger: Ledger, repo: Repo, token: str = "device-a") -> tuple:
    with pytest.raises(Pending) as e:
        sync(ledger.client(token), SOURCE, str(repo.path), NOW, DAY)
    return e.value.ask[2:]


# ───────────── rewritten, unreachable, disappeared ─────────────

def test_moves_of_a_branch(ledger, repo):
    """Forward, back, rewritten, new and removed are different, and no commit gets a second version or is deleted for any of them."""
    a, b, c = repo.commit("a"), repo.commit("b"), repo.commit("c")
    run(ledger, repo)
    main = lambda: {k: v for k, v in seen(ledger)["refs"]["refs/heads/main"].items() if k in ("commit", "change", "from")}

    repo.git("reset", "-q", "--hard", a)
    assert counts(run(ledger, repo)) == (1, 0, 0)
    assert main() == {"commit": a, "change": "back", "from": c} and set(seen(ledger)["unreachable"]) == {b, c}

    other = repo.commit("b, again")
    repo.git("checkout", "-q", "--detach", c)
    assert counts(run(ledger, repo)) == (2, 2, 0)                                       # b and c come back into view: read again, stored once
    assert main() == {"commit": other, "change": "forward", "from": a} and seen(ledger)["unreachable"] == []            # HEAD reaches them again
    assert seen(ledger)["refs"]["HEAD"] == {"oid": c, "type": "commit", "commit": c}

    repo.git("checkout", "-q", "-B", "main", c)
    repo.git("branch", "topic", a)
    run(ledger, repo)
    now = seen(ledger)
    assert main() == {"commit": c, "change": "rewritten", "from": other} and now["unreachable"] == [other]
    assert now["refs"]["refs/heads/topic"]["change"] == "new" and "change" not in now["refs"]["HEAD"]

    repo.git("branch", "-D", "topic")
    run(ledger, repo)
    assert seen(ledger)["removed"] == [{"commit": a}] and "refs/heads/topic" not in seen(ledger)["refs"]
    assert set(commits(ledger)) == {a, b, c, other}


def test_an_unreachable_commit_and_one_whose_object_is_gone(ledger, repo):
    a, b, c = repo.commit("a"), repo.commit("b"), repo.commit("c")
    run(ledger, repo)
    repo.git("reset", "-q", "--hard", a)
    run(ledger, repo)
    assert set(seen(ledger)["unreachable"]) == {b, c} and seen(ledger)["disappeared"] == []
    repo.prune()
    assert counts(run(ledger, repo)) == (1, 0, 0)
    assert seen(ledger)["unreachable"] == [] and set(seen(ledger)["disappeared"]) == {b, c}
    assert set(commits(ledger)) == {a, b, c} and counts(run(ledger, repo)) == (0, 0, 0)                   # told once, records kept


def test_rewritten_and_cleaned_up_between_two_runs(ledger, repo):
    a, b, c = repo.commit("a"), repo.commit("b"), repo.commit("c")
    run(ledger, repo)
    repo.git("reset", "-q", "--hard", b)
    d = repo.commit("d")
    repo.prune()
    assert counts(run(ledger, repo)) == (2, 2, 0)               # the position is gone, so everything is read again: nothing twice
    now = seen(ledger)
    assert now["disappeared"] == [c] and now["refs"]["refs/heads/main"] == {"oid": d, "type": "commit", "commit": d, "change": "unknown", "from": c}
    assert set(commits(ledger)) == {a, b, c, d}


# ───────────── shallow ─────────────

def test_a_shallow_boundary_and_the_history_behind_it(ledger, tmp_path):
    full = Repo(tmp_path / "full")
    c = [full.commit(f"c{i}", {"a": str(i)}) for i in range(5)]
    repo = Repo(tmp_path / "repo", "--depth", "2", clone=f"file://{full.path}")
    assert counts(run(ledger, repo)) == (3, 0, 0)
    got = commits(ledger)
    assert set(got) == {c[3], c[4]} and got[c[3]]["shallow"] is True and got[c[3]]["parents"] == [c[2]]     # the parent is named although it is not here
    assert "files" not in got[c[3]] and [f["status"] for f in got[c[4]]["files"]] == ["M"] and "shallow" not in got[c[4]]
    assert seen(ledger)["shallow"] == [c[3]] and seen(ledger)["undetermined"] == [] and "unreachable" not in seen(ledger)

    # one more commit, cut off right behind it: neither rewritten nor unreachable can be said
    c.append(full.commit("c5", {"a": "5"}))
    repo.git("fetch", "-q", "--depth", "1")
    repo.git("reset", "-q", "--hard", "origin/main")
    run(ledger, repo)
    now = seen(ledger)
    assert (now["shallow"], now["refs"]["refs/heads/main"]["change"]) == (sorted([c[3], c[5]]), "unknown")
    assert set(now["undetermined"]) == {c[3], c[4]} and "unreachable" not in now

    repo.git("fetch", "-q", "--unshallow")
    run(ledger, repo)
    now, all_ = seen(ledger), versions(ledger, "git.commit")
    assert (now["shallow"], now["unreachable"]) == ([], []) and "undetermined" not in now and set(all_) == set(c)
    assert {oid: len(v) for oid, v in all_.items()} == {c[0]: 1, c[1]: 1, c[2]: 1, c[3]: 2, c[4]: 1, c[5]: 2}
    for i in (3, 5):
        first, last = all_[c[i]]
        assert "shallow" not in last and last["files_against"] == c[i - 1] and [f["path"] for f in last["files"]] == ["a"]
        assert {k: last[k] for k in first if k != "shallow"} == {k: v for k, v in first.items() if k != "shallow"}
    assert counts(run(ledger, repo)) == (0, 0, 0)


def test_unreachable_is_about_the_repository_not_about_what_was_received(ledger, tmp_path):
    """b is received at a boundary. Its parent a arrives, and both lose their last reference before the next run: a is unreachable and was never received."""
    full = Repo(tmp_path / "full")
    a, b = full.commit("a"), full.commit("b")
    repo = Repo(tmp_path / "repo", "--depth", "1", clone=f"file://{full.path}")
    run(ledger, repo)
    repo.git("fetch", "-q", "--unshallow")
    repo.git("checkout", "-q", "--orphan", "other")
    c = repo.commit("c")
    for name in ("refs/heads/main", "refs/remotes/origin/main"):
        repo.git("update-ref", name, c)
    run(ledger, repo)
    assert set(seen(ledger)["unreachable"]) == {a, b} and set(versions(ledger, "git.commit")) == {b, c}

    repo.git("branch", "again", b)
    run(ledger, repo)
    assert seen(ledger)["unreachable"] == [] and set(versions(ledger, "git.commit")) == {a, b, c}


# ───────────── asked first, then read ─────────────

ASK, SEND = "POST /v1/exchange", "PUT /v1/batches"


@pytest.fixture()
def steps(ledger, repo, monkeypatch) -> list[str]:
    """What happens, in order: requests to the ledger, looks at the repository (also whether a file is there), programs started, temporary folders made."""
    out = []

    def watch(where: object, name: str, step) -> None:
        real = getattr(where, name)

        def call(*args, **more):
            out.extend(step(*args))
            return real(*args, **more)
        monkeypatch.setattr(where, name, call)

    def inside(path: object = None, *_) -> list[str]:
        return [str(path)] if isinstance(path, (str, Path)) and Path(path).is_relative_to(repo.path) else []

    for where, name in ((os, "stat"), (os, "lstat"), (os, "listdir"), (os, "scandir"), (os, "open"), (io, "open"), (builtins, "open")):
        watch(where, name, inside)
    watch(subprocess, "Popen", lambda command, *_: [f"{Path(command[0]).name} {command[1]}"])
    watch(tempfile, "mkdtemp", lambda *_: ["temporary folder"])
    watch(ledger, "answer", lambda request: [f"{request.method} {'/'.join(request.url.path.split('/')[:3])}"])
    return out


@pytest.mark.parametrize("known", [False, True], ids=["new source", "known source"])
@pytest.mark.parametrize("activity", [COLLECT, RETAIN])
def test_a_source_that_is_not_allowed_is_not_looked_at(ledger, repo, steps, activity, known):
    """Not even the names of its references are copied. Once allowed, it is read from where it stood."""
    a = repo.commit("a")
    if known:
        run(ledger, repo)
    before = json.loads(json.dumps(ledger.cursors))
    b = repo.commit("b")
    ledger.decisions[(SOURCE, activity, HERE)] = (DENY, None)
    steps.clear()
    with pytest.raises(UploadError) as e:
        run(ledger, repo)
    assert (e.value.status, [d["activity"] for d in e.value.body["denied"]], steps) == (403, [activity], [ASK])
    assert ledger.cursors == before and set(commits(ledger)) == ({a} if known else set())

    del ledger.decisions[(SOURCE, activity, HERE)]
    assert counts(run(ledger, repo)) == (2 if known else 3, 0, 0) and set(commits(ledger)) == {a, b}
    assert counts(run(ledger, repo)) == (0, 0, 0)


def test_a_source_that_waits_for_the_owner_is_not_looked_at(ledger, repo, steps):
    """A new source, another device, and the device that wrote before the owner handed the stream over."""
    def waits(claim: str, token: str) -> tuple:
        before = json.dumps([ledger.cursors, len(ledger.rows)])
        steps.clear()
        ask = _question(ledger, repo, token)
        assert (ask[0], steps, json.dumps([ledger.cursors, len(ledger.rows)])) == (claim, [ASK], before)
        return SOURCE, "history", *ask

    def reads(token: str) -> dict:
        steps.clear()
        got = sync(ledger.client(token), SOURCE, str(repo.path), NOW, DAY)
        assert steps[0] == ASK and {f"{repo.dir}/HEAD", f"{repo.dir}/refs/heads/main", "temporary folder", "git config", "git rev-list"} <= set(steps)
        return got

    a = repo.commit("a")
    ledger.confirm(*waits("new-source", "device-a"))
    assert counts(reads("device-a")) == (2, 0, 0) and counts(reads("device-a")) == (0, 0, 0)
    ledger.confirm(*waits("device", "device-b"))
    waits("device", "device-a")                                 # the confirmation is for the other one and stays for it
    assert counts(reads("device-b")) == (1, 0, 0) and set(commits(ledger)) == {a}
    waits("device", "device-a")


@pytest.mark.parametrize("stored", [False, True], ids=["while a page is on its way", "after a page is stored"])
@pytest.mark.parametrize("activity", [COLLECT, RETAIN])
def test_a_refusal_during_a_run_ends_it(ledger, repo, steps, monkeypatch, activity, stored):
    """The position stays behind the last page that was stored and says nothing of `down`. Nothing is read after the refusal. Once allowed, the rest follows."""
    monkeypatch.setattr(git_history, "PAGE", 1)
    a = repo.commit("a")
    run(ledger, repo)
    b, c = repo.commit("b"), repo.commit("c")
    real, valid = ledger.accept, []

    def accept(raw, device):
        answer = real(raw, device) if stored else None
        valid.append(json.loads(json.dumps(ledger.cursors)))
        ledger.decisions[(SOURCE, activity, HERE)] = (DENY, None)
        return answer if stored else real(raw, device)
    ledger.accept = accept
    with pytest.raises(UploadError) as e:
        run(ledger, repo)
    assert (e.value.status, steps[-1], [ledger.cursors]) == (403, ASK if stored else SEND, valid)
    assert "down" not in entry(ledger) and set(commits(ledger)) == {a, *([b] if stored else [])}

    ledger.accept = real
    del ledger.decisions[(SOURCE, activity, HERE)]
    assert counts(run(ledger, repo)) == (2 if stored else 3, 0, 0) and set(commits(ledger)) == {a, b, c}
    assert seen(ledger)["refs"]["refs/heads/main"] == {"oid": c, "type": "commit", "commit": c, "change": "forward", "from": a}


# ───────────── what is read, run and changed ─────────────

def test_nothing_in_the_repository_is_run_and_nothing_is_changed(ledger, tmp_path):
    """Every setting that makes git start a program points to one that leaves a mark. That the marks work is shown with git itself."""
    repo, marks = Repo(tmp_path / "repo"), tmp_path / "marks"
    text = "".join(f"{i}\n" for i in range(50))
    repo.commit("one", {"a.txt": text, ".gitattributes": "* diff=trap filter=trap merge=trap\n"})
    repo.commit("two", {"a.txt": None, "b.txt": text + "x\n"})
    marks.mkdir()
    trap = tmp_path / "trap"
    trap.write_text(f"#!/bin/sh\necho x >> '{marks}/ran'\ncat\n")
    trap.chmod(0o755)
    for hook in ("post-checkout", "pre-commit", "reference-transaction", "post-index-change", "pre-auto-gc", "fsmonitor-watchman", "post-commit"):
        shutil.copy(trap, repo.dir / "hooks" / hook)
    for key in ("diff.external", "diff.trap.command", "diff.trap.textconv", "filter.trap.clean", "filter.trap.smudge", "filter.trap.process", "core.fsmonitor",
                "core.pager", "pager.log", "core.sshCommand", "core.editor", "gpg.program", "credential.helper", "core.alternateRefsCommand",
                "remote.origin.uploadpack", "uploadpack.packObjectsHook", "alias.rev-list"):
        repo.git("config", key, str(trap))
    repo.git("config", "remote.origin.url", f"ext::{trap}")
    repo.git("config", "remote.origin.promisor", "true")
    repo.git("config", "include.path", str(tmp_path / "outside"))
    (tmp_path / "outside").write_text(f"[core]\n\thooksPath = {marks}\n[extensions]\n\tunheardof = true\n")
    before = everything(repo.path)
    assert run(ledger, repo)["new"] == 3 and run(ledger, repo)["new"] == 0
    assert everything(repo.path) == before and list(marks.iterdir()) == []
    assert not list(Path(os.environ.get("TMPDIR", "/tmp")).glob("git-history-*"))                      # the copy of the references is gone, too

    repo.git("config", "--unset", "include.path")
    repo.git("log", "-1", "-p", "--ext-diff")
    assert (marks / "ran").exists()


@pytest.mark.parametrize("init, handed_over", [
    ([], set()), (["--object-format=sha256", "--ref-format=reftable"], {b"extensions.objectformat\nsha256", b"extensions.refstorage\nreftable"})],
    ids=["no extensions", "two extensions"])
def test_git_hands_over_nothing_of_the_config_but_the_extensions(ledger, tmp_path, monkeypatch, init, handed_over):
    """The declaration leaves out the addresses of remotes. They do not reach the collector at all, not even to be dropped there."""
    repo = Repo(tmp_path / "repo", *init)
    repo.git("config", "remote.origin.url", "https://ada:word@remote.invalid/invented.git")
    a = repo.commit("a")
    real, got = subprocess.run, []

    def watched(command, *args, **more):
        done = real(command, *args, **more)
        if command[1] == "config":
            got.append(done.stdout)
        return done
    monkeypatch.setattr(subprocess, "run", watched)
    run(ledger, repo)
    assert [set(out.split(b"\0")) - {b""} for out in got] == [handed_over] and set(commits(ledger)) == {a}


def test_a_read_only_repository_can_be_read(ledger, repo):
    repo.commit("one", {"a": "1"})
    folders = [repo.path, *(p for p in repo.path.rglob("*") if p.is_dir())]
    for p in folders:
        p.chmod(0o555)
    try:
        assert run(ledger, repo)["new"] == 2
    finally:
        for p in folders:
            p.chmod(0o755)


def test_replacements_and_grafts_do_not_change_what_a_commit_says(ledger, repo):
    a, b, c = repo.commit("a"), repo.commit("b"), repo.commit("c")
    repo.git("replace", "--graft", c, a)
    (repo.dir / "info").mkdir(exist_ok=True)
    (repo.dir / "info/grafts").write_text(f"{b}\n")
    run(ledger, repo)
    got = commits(ledger)
    assert got[c]["parents"] == [b] and got[b]["parents"] == [a] and set(got) == {a, b, c, repo.git("rev-parse", f"refs/replace/{c}")}


def _linked(repo: Repo, tmp_path: Path) -> Path:
    repo.git("worktree", "add", "-q", "--detach", str(tmp_path / "linked"))
    return tmp_path / "linked"


def _inside(repo: Repo, tmp_path: Path) -> Path:
    (repo.path / "folder").mkdir()
    return repo.path / "folder"


def _borrowing(repo: Repo, tmp_path: Path) -> Path:
    return Repo(tmp_path / "borrows", "--shared", clone=str(repo.path)).path


def _partial(repo: Repo, tmp_path: Path) -> Path:
    return Repo(tmp_path / "partial", "--no-checkout", "--filter=blob:none", clone=f"file://{repo.path}").path


def _linked_objects(repo: Repo, tmp_path: Path) -> Path:
    shutil.copytree(repo.path, tmp_path / "copy")
    shutil.rmtree(tmp_path / "copy/.git/objects")
    (tmp_path / "copy/.git/objects").symlink_to(repo.dir / "objects")
    return tmp_path / "copy"


def _linked_folder(repo: Repo, tmp_path: Path) -> Path:
    (tmp_path / "front").mkdir()
    (tmp_path / "front/.git").symlink_to(repo.dir)
    return tmp_path / "front"


def _linked_reference(repo: Repo, tmp_path: Path) -> Path:
    (tmp_path / "elsewhere").write_text(repo.git("rev-parse", "HEAD"))
    (repo.dir / "refs/heads/link").symlink_to(tmp_path / "elsewhere")
    return repo.path


def _pipe(repo: Repo, tmp_path: Path) -> Path:
    os.mkfifo(repo.dir / "refs/heads/pipe")
    return repo.path


def _unknown_format(repo: Repo, tmp_path: Path) -> Path:
    with (repo.dir / "config").open("a") as f:
        f.write("[extensions]\n\tnewStorage = 1\n")
    return repo.path


@pytest.mark.parametrize("make, why", [
    (_linked, ".git 不是文件夹"), (_linked_folder, ".git 不是文件夹"), (_inside, "不是 Git 仓库"), (lambda repo, tmp_path: tmp_path / "none", "不是 Git 仓库"),
    (_borrowing, "没有声明"), (_partial, "partial clone"), (_linked_objects, "符号链接"), (_linked_reference, "符号链接"), (_pipe, "特殊文件"),
    (_unknown_format, "不认得的仓库格式")], ids=lambda x: getattr(x, "__name__", None))
def test_only_the_declared_repository_is_read(ledger, repo, tmp_path, make, why):
    """Whatever leads outside, or cannot be read completely, is refused. Nothing is taken from the folder around it."""
    repo.commit("one", {"a": "1"})
    stops(ledger, make(repo, tmp_path), why)
    assert ledger.rows == {}


# ───────────── a failed scan is not a deletion ─────────────

def _empty_reference(repo: Repo) -> None:
    """After a power cut. Git leaves the branch out and only warns."""
    (repo.dir / "refs/heads/kept").write_text("")


def _reference_to_nothing(repo: Repo) -> None:
    (repo.dir / "refs/heads/kept").write_text("1" * 40 + "\n")


def _no_folder(repo: Repo) -> None:
    repo.path.rename(repo.path.with_name("moved"))


def _an_empty_folder(repo: Repo) -> None:
    _no_folder(repo)
    repo.path.mkdir()


def _a_missing_commit(repo: Repo) -> None:
    lost = repo.commit("four")
    repo.commit("five")
    repo.loose(lost).unlink()


def _locked(repo: Repo) -> None:
    (repo.dir / "refs").chmod(0)


def _locked_config(repo: Repo) -> None:
    """Git ends as if there were no extensions (1) and only warns."""
    (repo.dir / "config").chmod(0)


@pytest.mark.parametrize("damage, why", [(_empty_reference, "没读成"), (_reference_to_nothing, "对象不在"), (_no_folder, "不是 Git 仓库"),
                                         (_an_empty_folder, "不是 Git 仓库"), (_a_missing_commit, "没读成"), (_locked, "PermissionError"),
                                         (_locked_config, "没读成")])
def test_a_repository_that_cannot_be_read_completely_keeps_its_position(ledger, repo, tmp_path, damage, why):
    repo.commit("one")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit("two"), repo.commit("three")
    repo.git("branch", "kept")
    run(ledger, repo)
    shutil.copytree(repo.path, tmp_path / "good", symlinks=True)
    damage(repo)
    try:
        stops(ledger, repo, why)
        stops(ledger, repo, why)
    finally:
        if damage is _locked:
            (repo.dir / "refs").chmod(0o755)
    assert str(repo.path) not in json.dumps(ledger.cursors)                                                  # the reason names no path
    assert counts(run(ledger, tmp_path / "good")) == (0, 0, 0) and "down" not in entry(ledger)               # readable again: nothing had changed


def test_one_unreadable_commit_does_not_stop_the_others(ledger, repo):
    """The commit is there, its tree is not. It is named, tried again, and delivered once the tree is back."""
    one, two, three = repo.commit("one", {"a": "1"}), repo.commit("two", {"a": "2"}), repo.commit("three", {"a": "2", "b": "3"})
    repo.git("checkout", "-q", "--orphan", "other")
    four = repo.commit("four", {"c": "4"})
    tree = repo.loose(repo.git("rev-parse", f"{four}^{{tree}}"))
    kept = tree.read_bytes()
    tree.unlink()
    got = run(ledger, repo)
    assert (got["new"], got["stuck"], got["lost"]) == (4, 1, 0) and set(commits(ledger)) == {one, two, three}
    assert list(entry(ledger)["stuck"]) == [four] and DAY in entry(ledger)["stuck"][four]
    assert run(ledger, repo)["stuck"] == 1
    tree.write_bytes(kept)
    got = run(ledger, repo)
    assert (got["new"], got["stuck"], got["lost"]) == (1, 0, 0) and four in commits(ledger) and "stuck" not in entry(ledger)


@pytest.mark.parametrize("last, why", [(True, "没读成"), (False, "对不上")], ids=["a branch names it", "inside the history"])
def test_a_commit_whose_content_does_not_match_its_id_stops_the_run(ledger, repo, last, why):
    """Inside the history git says nothing and follows the parents of the wrong content, past `hidden`. The position must not move over that."""
    one, hidden, two = repo.commit("one"), repo.commit("hidden"), repo.commit("two")
    after = [] if last else [repo.commit("after")]
    repo.git("checkout", "-q", "-b", "side", one)
    three = repo.commit("three")
    right = repo.loose(two).read_bytes()
    repo.loose(two).chmod(0o644)
    repo.loose(two).write_bytes(repo.loose(three).read_bytes())
    stops(ledger, repo, why)
    repo.loose(two).write_bytes(right)
    run(ledger, repo)
    assert set(commits(ledger)) == {one, hidden, two, three, *after}


def test_a_commit_that_was_never_readable_and_then_goes_is_lost(ledger, repo):
    one = repo.commit("one", {"a": "1"})
    repo.git("checkout", "-q", "-b", "side")
    two = repo.commit("two", {"b": "2"})
    repo.loose(repo.git("rev-parse", f"{two}^{{tree}}")).unlink()
    assert run(ledger, repo)["stuck"] == 1
    repo.git("symbolic-ref", "HEAD", "refs/heads/main")
    repo.git("branch", "-D", "side")
    repo.loose(two).unlink()
    got = run(ledger, repo)
    assert (got["stuck"], got["lost"]) == (0, 1) and set(commits(ledger)) == {one}
    lost = entry(ledger)["lost"]
    assert (lost["n"], lost["last"], lost["day"]) == (1, two, DAY) and run(ledger, repo)["lost"] == 1


def test_records_and_files_the_ledger_refuses_are_set_aside(ledger, repo):
    c = [repo.commit(f"c{i}" if i != 3 else "x" * 9000, {"a": str(i)}) for i in range(5)]
    real_answer, real_store = ledger.answer, ledger.accept

    def answer(request):
        if request.url.path.startswith("/v1/blobs/sha256") and len(request.content) > 5000:
            return httpx.Response(413, json={"detail": "文件太大"})
        return real_answer(request)

    def accept(raw, device):
        lines = git_history_lines(raw)
        bad = [i for i, line in enumerate(lines, 1) if line.get("payload", {}).get("oid") == c[1]]
        return httpx.Response(422, json={"error": "bad_batch", "bad": [{"line": i, "error": "refused for the test"} for i in bad]}) if bad else real_store(raw, device)
    ledger.answer, ledger.accept = answer, accept
    got = run(ledger, repo)
    assert (got["new"], got["stuck"]) == (4, 2) and set(commits(ledger)) == {c[0], c[2], c[4]} and set(entry(ledger)["stuck"]) == {c[1], c[3]}
    assert "refused for the test" in entry(ledger)["stuck"][c[1]] and "太大" in entry(ledger)["stuck"][c[3]]
    ledger.answer, ledger.accept = real_answer, real_store
    got = run(ledger, repo)
    assert (got["new"], got["stuck"]) == (2, 0) and set(commits(ledger)) == set(c)


def git_history_lines(raw: bytes) -> list[dict]:
    from local_helper import ingest
    return [json.loads(x) for x in ingest._decompress(raw, None)[0].splitlines()]


# ───────────── which repository, which device, what stays in the bookmark ─────────────

def test_the_operator_says_which_repository_a_source_stands_for(ledger, repo, tmp_path):
    """Only the command says so. Common commits prove nothing: they start no source, and the check only refuses a repository that has none of them."""
    a, b = repo.commit("a"), repo.commit("b")
    run(ledger, repo)
    clone = Repo(tmp_path / "clone", clone=str(repo.path))
    run(ledger, clone)                                          # the operator named the clone for the same source
    assert set(commits(ledger)) == {a, b}                       # an id is the same commit in every copy

    before = json.dumps([ledger.cursors, len(ledger.rows)])
    with pytest.raises(Pending) as e:                           # every commit is known, but not under this source
        sync(ledger.client(), "mac:git:fork", str(clone.path), NOW, DAY)
    assert e.value.ask[:3] == ("mac:git:fork", "history", "new-source") and json.dumps([ledger.cursors, len(ledger.rows)]) == before

    fork = Repo(tmp_path / "fork", clone=str(repo.path))
    c = fork.commit("only in the fork")
    run(ledger, fork)                                           # a mistake of the operator that is not noticed, as the declaration says
    assert set(commits(ledger)) == {a, b, c}

    other = Repo(tmp_path / "other")
    other.commit("another history")
    stops(ledger, other, "以前收过的提交一个都不在")


@pytest.mark.parametrize("known", [False, True], ids=["new source", "known source"])
def test_an_empty_path_is_refused_before_anything_is_asked_or_read(ledger, repo, steps, tmp_path, monkeypatch, capsys, known):
    """A quoted variable that was never set. Path("") is the working directory, here a repository that nobody named."""
    chosen = Repo(tmp_path / "chosen")
    if known:
        run(ledger, chosen)                                     # allowed and confirmed. No commit yet: nothing received that another repository could lack
    repo.commit("not chosen")
    monkeypatch.chdir(repo.path)
    monkeypatch.setattr(git_history, "Client", lambda url, token: ledger.client(token))
    monkeypatch.setenv("LOCAL_HELPER_URL", "http://ledger.invalid")
    monkeypatch.setenv("LOCAL_HELPER_TOKEN", "device-a")
    before = json.dumps([ledger.cursors, versions(ledger, "git.refs"), sorted(ledger.files)])
    steps.clear()
    with pytest.raises(NotNow, match="仓库的路径是空的") as e:
        sync(ledger.client(), SOURCE, "", NOW, DAY)
    assert git_history.main([SOURCE, ""]) == 1 and capsys.readouterr().err == f"{e.value}\n"
    assert steps == [] and json.dumps([ledger.cursors, versions(ledger, "git.refs"), sorted(ledger.files)]) == before and commits(ledger) == {}

    assert counts(run(ledger, chosen)) == (0 if known else 1, 0, 0)
    monkeypatch.chdir(chosen.path)
    assert git_history.main([SOURCE, "."]) == 0 and json.loads(capsys.readouterr().out)["new"] == 0
    assert commits(ledger) == {} and not [s for s in steps if s.startswith(str(repo.path))]


@pytest.mark.parametrize("path", [".", " ", "~", "''"])
def test_a_path_means_what_is_written(ledger, tmp_path, monkeypatch, path):
    """The working directory when it is named. A blank, a tilde and quotes are names of folders, and the repository around them is another one."""
    here = Repo(tmp_path / "here")
    here.commit("here")
    named = here if path == "." else Repo(here.path / path)
    a = named.commit("named")
    monkeypatch.chdir(here.path)
    run(ledger, Path(path))
    assert a in commits(ledger) and set(commits(ledger)) == set(named.git("rev-list", "--all").split())


def test_a_new_token_compares_nothing(ledger, repo):
    a = repo.commit("a")
    repo.git("branch", "side")
    run(ledger, repo)
    marks = set(entry(ledger)["refs"])
    b = repo.commit("b")
    assert counts(run(ledger, repo, token="device-b")) == (2, 0, 0)
    assert len(marks) == len(entry(ledger)["refs"]) == 3 and not marks & set(entry(ledger)["refs"])         # the names are marked with the token
    now = seen(ledger)
    assert now["compared"] is False and now["removed"] == [] and not any("change" in r for r in now["refs"].values()) and set(commits(ledger)) == {a, b}


def test_the_bookmark_and_the_ids_name_nothing(ledger, repo):
    """Both outlive an erasure. A guess at the name of a branch cannot be tested against them without the token."""
    repo.commit("a secret subject", {"secret.txt": "secret"})
    repo.git("branch", "secret")
    repo.git("tag", "secret-blob", repo.git("rev-parse", "HEAD:secret.txt"))
    run(ledger, repo)
    left = json.dumps([ledger.cursors, [k[2] for k in ledger.rows]])
    guesses = ["secret", "refs/heads/secret", repo.git("rev-parse", "HEAD:secret.txt"), "example.invalid", str(repo.path)]
    guesses += [h(g.encode()).hexdigest()[:16] for g in guesses for h in (hashlib.sha1, hashlib.sha256)]
    assert "secret" in json.dumps(list(versions(ledger, "git.refs").values())) and not [g for g in guesses if g in left]


def test_a_symbolic_reference_that_points_nowhere_does_not_stop_the_run(ledger, repo):
    """origin/HEAD after the default branch was renamed. Git leaves it out without a warning."""
    a = repo.commit("a")
    repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    assert counts(run(ledger, repo)) == (2, 0, 0) and set(seen(ledger)["refs"]) == {"HEAD", "refs/heads/main"} and set(commits(ledger)) == {a}


def test_an_empty_repository_and_its_first_commit(ledger, repo):
    assert counts(run(ledger, repo)) == (1, 0, 0) and seen(ledger)["refs"] == {"HEAD": {"symref": "refs/heads/main"}}
    a = repo.commit("a")
    assert counts(run(ledger, repo)) == (2, 0, 0) and set(commits(ledger)) == {a} and seen(ledger)["refs"]["refs/heads/main"]["change"] == "new"


def test_the_command_takes_one_source_and_one_repository(capsys):
    assert git_history.main([]) == git_history.main(["mac:git:example"]) == 2 and "来源编号" in capsys.readouterr().out
