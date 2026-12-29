"""collectors/codex_sessions.py on invented sessions (#42). No database and no service: `pytest --noconftest` is enough.

The committed samples are tests/fixtures/codex-sessions/. The other tests build theirs in a temporary folder."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import pytest

from collectors import codex_sessions
from collectors.codex_sessions import ALLOWLIST, Mark, Refused, inventory

SAMPLES = Path(__file__).parent / "fixtures" / "codex-sessions"
AURORA, BOREALIS = "/synthetic/aurora", "/synthetic/borealis"
FILES = ["aurora.jsonl", "borealis.jsonl", "unknown-events.jsonl", "two-projects.jsonl", "other-format.jsonl"]
WATCHED: list | None = None


def _hook(event: str, args: tuple) -> None:
    if WATCHED is not None and event in ("open", "os.listdir", "os.scandir", "glob.glob", "subprocess.Popen", "socket.connect") \
            and not isinstance(args[0], int):           # a number is a file that was already reported when it was opened
        WATCHED.append((event, args[0]))


sys.addaudithook(_hook)         # Python's own report of every file it opens. It cannot be removed, only told to stop listening


@contextmanager
def watching(monkeypatch):
    """Everything opened, listed, started and parsed, in order."""
    global WATCHED
    loads = json.loads

    def parsed(text, *a, **k):
        WATCHED.append(("parse", None))
        return loads(text, *a, **k)
    monkeypatch.setattr(codex_sessions.json, "loads", parsed)
    WATCHED = seen = []
    try:
        yield seen
    finally:
        WATCHED = None
        monkeypatch.undo()


def line(type_: object, payload: object, at: str | None = "2026-12-07T10:00:00+01:00") -> dict:
    return {"timestamp": at, "type": type_, "payload": payload}


def meta(cwd: object = AURORA, id_: str = "s-1") -> dict:
    return line("session_meta", {"id": id_, "cwd": cwd})


def turn(cwd: object = AURORA) -> dict:
    return line("turn_context", {"cwd": cwd})


def message(*texts: str, role: str = "user") -> dict:
    return line("response_item", {"type": "message", "role": role, "content": [{"type": "input_text", "text": t} for t in texts]})


def sent(text: str) -> dict:
    return line("event_msg", {"type": "user_message", "message": text})


def shown(text: str) -> dict:
    return line("event_msg", {"type": "agent_message", "message": text})


def raw(*lines: dict | bytes) -> bytes:
    return b"".join(x if isinstance(x, bytes) else json.dumps(x).encode() + b"\n" for x in lines)


def folder(at: Path, listed: tuple = (AURORA,), **files: bytes) -> Path:
    """A folder with these sessions, all of them listed with these projects."""
    at.mkdir(exist_ok=True)
    for name, data in files.items():
        (at / f"{name}.jsonl").write_bytes(data)
    (at / ALLOWLIST).write_text("".join("\t".join([hashlib.sha256(d).hexdigest(), f"{n}.jsonl", *listed]) + "\n" for n, d in files.items()))
    return at


def one(tmp_path: Path, *lines: dict | bytes, projects: tuple = (AURORA,)) -> codex_sessions.Session:
    return inventory(folder(tmp_path / "samples", projects, s=raw(*lines)), ["s.jsonl"], projects)[0]


def marked(event: codex_sessions.Event) -> list[tuple[str, str]]:
    return [(m.kind, p.text[m.start:m.end]) for p in event.parts for m in p.marks]


def texts(session: codex_sessions.Session) -> list[tuple[int, str, str]]:
    return [(e.at.line, e.kind, p.text) for e in session.events for p in e.parts]


def refusal(*args) -> tuple[str, str]:
    with pytest.raises(Refused) as e:
        inventory(*args)
    return e.value.reason, e.value.name


# ───────────── the samples ─────────────

def test_a_whole_session_is_mapped():
    s, = inventory(SAMPLES, ["aurora.jsonl"], [AURORA])
    assert (s.session, s.project, s.missing, s.refused, s.references) == ("aurora-session-1", AURORA, (), None, ())
    assert [(e.at.line, e.kind, e.role) for e in s.events] == [
        (1, "session", None), (2, "message", "developer"), (3, "message", "user"), (4, "turn", None), (5, "message", "user"), (6, "submitted", "user"),
        (7, "reasoning", None), (8, "tool_call", None), (9, "tool_output", None), (10, "shown", "assistant"), (11, "message", "assistant")]
    assert [(e.tool, e.call_id) for e in s.events[7:9]] == [("shell", "call-1"), (None, "call-1")]
    assert {e.project for e in s.events} == {AURORA}
    # line 9 says it was earlier than line 8: the order of the file stays, and so does the time
    assert [(e.time, e.t_event_ms) for e in s.events[7:9]] == [("2026-12-07T09:00:03.000Z", 1796634003000), ("2026-12-07T09:00:02.900Z", 1796634002900)]
    assert all(e.tz_offset_min is None and "tz_offset_min" in e.missing for e in s.events)      # `Z` is not a local time zone


def test_several_projects_keep_their_own_sessions():
    a, b = inventory(SAMPLES, FILES[:2], [AURORA, BOREALIS])
    assert (a.project, b.project) == (AURORA, BOREALIS)
    assert b.session is None and b.missing == ("session",)          # not made up from the name of the file
    assert [(e.t_event_ms, e.tz_offset_min) for e in b.events[:2]] == [(1796639400000, 480), (1796639405000, 480)]


def test_one_session_in_two_projects():
    s, = inventory(SAMPLES, ["two-projects.jsonl"], [AURORA, BOREALIS])
    assert [(e.at.line, e.scope, e.kind, e.project, e.cwd) for e in s.events] == [
        (1, 1, "session", AURORA, AURORA), (2, 1, "message", AURORA, None), (3, 3, "turn", BOREALIS, BOREALIS), (4, 3, "submitted", BOREALIS, None),
        (5, 5, "turn", AURORA, f"{AURORA}/lamps"), (6, 5, "message", AURORA, None), (7, 5, "submitted", AURORA, None)]
    assert [e.t_event_ms for e in s.events] == sorted(e.t_event_ms for e in s.events) and not s.references


def test_missing_fields_are_named():
    *_, no_time, no_role, no_call = inventory(SAMPLES, ["borealis.jsonl"], [BOREALIS])[0].events
    assert (no_time.time, no_time.t_event_ms, no_time.missing) == (None, None, ("time", "t_event_ms", "tz_offset_min", "author"))
    assert (no_role.time, no_role.t_event_ms) == ("2026-12-07 18:31", None)     # without an offset it is no instant
    assert (no_role.role, no_role.parts, no_role.unmapped) == (None, (), 1) and "role" in no_role.missing
    assert (no_call.call_id, no_call.missing, no_call.unmapped) == (None, ("call_id",), 1)


def test_material_is_marked_and_no_author_is_named():
    a, b = inventory(SAMPLES, FILES[:2], [AURORA, BOREALIS])
    by_line = {e.at.line: e for e in a.events}
    assert marked(by_line[5]) == marked(by_line[6]) == [("quote", "> Dana wrote: the lamp is blue\n"), ("code", "```\nassert lamp == \"green\"\n```\n")]
    # sent under the role `user`, but by the program. The line does not show that, so it claims nothing either way
    assert (by_line[3].kind, by_line[3].role, marked(by_line[3])) == ("message", "user", [])
    pasted = b.events[1]
    assert (pasted.kind, marked(pasted), pasted.missing) == ("submitted", [("paste", "[Pasted Content 2048 chars]")], ("author", "pasted_text"))
    assert b.events[2].unmapped == 1            # the image is counted
    assert all(("author" in e.missing) == bool(e.parts) for s in (a, b) for e in s.events)
    assert "Dana" not in {e.role for e in a.events}


def test_unknown_events_leave_only_a_reference():
    s, = inventory(SAMPLES, ["unknown-events.jsonl"], [AURORA])
    assert [(r.line, r.reason) for r in s.references] == [(2, "unknown_event"), (3, "unknown_event"), (4, "unknown_event"), (5, "unknown_event"),
                                                          (6, "unknown_event"), (7, "not_json"), (9, "unknown_scope"), (10, "incomplete_line")]
    assert [e.at.line for e in s.events] == [1]         # lines 4, 5 and 7 show no type, so each may have changed the project or the session
    data = (SAMPLES / "unknown-events.jsonl").read_bytes()
    assert [data[r.offset:r.offset + r.length] for r in s.references] == [data.splitlines(keepends=True)[r.line - 1] for r in s.references]


def test_another_format_is_refused_as_a_whole(monkeypatch):
    with watching(monkeypatch) as seen:
        s, = inventory(SAMPLES, ["other-format.jsonl"], [AURORA])
    assert s == codex_sessions.Session("other-format.jsonl", refused="unknown_format")
    assert seen.count(("parse", None)) == 1


def test_nothing_that_was_not_taken_is_shown():
    out = json.dumps([asdict(s) for s in inventory(SAMPLES, FILES, [AURORA, BOREALIS])])
    text = b"".join((SAMPLES / f).read_bytes() for f in FILES).decode()
    for word in ("INVENTED-", "UNKNOWN-", "OTHER-FORMAT-"):
        assert word in text and word not in out


def test_every_line_is_accounted_for():
    for s in inventory(SAMPLES, FILES[:4], [AURORA, BOREALIS]):
        lines = (SAMPLES / s.file).read_bytes().splitlines()
        assert sorted([e.at.line for e in s.events] + [r.line for r in s.references]) == [n for n, x in enumerate(lines, 1) if x.strip()]


# ───────────── what may be read ─────────────

def test_only_the_selected_files_are_opened_and_all_before_parsing(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".codex" / "sessions").mkdir(parents=True)
    (home / ".codex" / "sessions" / "real.jsonl").write_bytes(raw(meta()))
    monkeypatch.setenv("HOME", str(home))
    at = folder(tmp_path / "samples", (AURORA, str(home)), a=raw(meta(str(home)), sent("one")), b=raw(meta(), sent("two")), c=raw(meta()))
    with watching(monkeypatch) as seen:
        inventory(at, ["b.jsonl", "a.jsonl"], [AURORA, str(home)])
    # neither c.jsonl nor the home folder, though a session names it, and no listing. The four lines are parsed after the last file is read
    assert seen == [("open", str(at)), ("open", ALLOWLIST), ("open", "b.jsonl"), ("open", "a.jsonl"), *[("parse", None)] * 4]


def opened(seen: list) -> list[str]:
    return [what for event, what in seen if event == "open"][1:]        # after the folder itself


def test_a_listed_file_of_an_unselected_project_is_not_opened(monkeypatch):
    with watching(monkeypatch) as seen:
        a, b = inventory(SAMPLES, ["aurora.jsonl", "borealis.jsonl"], [AURORA])
    assert opened(seen) == [ALLOWLIST, "aurora.jsonl"]
    assert b == codex_sessions.Session("borealis.jsonl", refused="project_not_selected")
    assert [a] == inventory(SAMPLES, ["aurora.jsonl"], [AURORA]) and a.events           # the mistake changes nothing for the right one


@pytest.mark.parametrize("projects,read", [([AURORA], False), ([BOREALIS], False), (["/synthetic/aurora-old", BOREALIS], False),
                                           ([f"{AURORA}/lamps", BOREALIS], False), ([AURORA, BOREALIS], True), (["/synthetic"], True)])
def test_a_file_of_two_projects_needs_both(monkeypatch, projects, read):
    with watching(monkeypatch) as seen:
        s, = inventory(SAMPLES, ["two-projects.jsonl"], projects)
    assert opened(seen) == [ALLOWLIST, *["two-projects.jsonl"] * read]
    assert (s.refused, bool(s.events)) == ((None, True) if read else ("project_not_selected", False))


@pytest.mark.parametrize("bad", ["{sha}\ts.jsonl", "{sha}\ts.jsonl\t", "{sha}\ts.jsonl\taurora", "{sha}\ts.jsonl\t/", "{sha}\ts.jsonl\t/synthetic/../aurora",
                                 "{sha}  s.jsonl", "{sha}\ts.jsonl\t" + AURORA + "\t", "{sha}\tok.jsonl\t" + BOREALIS, "\udcff",
                                 *[f"{sha}\ts.jsonl\t{BOREALIS}" for sha in ("", "0", "g" * 64, "A" * 64, "{sha}0", "{sha} ")],
                                 *[f"{{sha}}\t{name}\t{BOREALIS}" for name in ("", ".", "..", "../s.jsonl", "sub/s.jsonl", "s\0.jsonl")]])
def test_a_list_that_is_not_clear_opens_nothing(tmp_path, monkeypatch, bad):
    """No project, one that is no folder, the form of `shasum`, a name listed twice, bytes that are no text, no SHA-256, no file name. The file
    that is asked for has a good line of its own, the first one."""
    at = folder(tmp_path / "samples", ok=raw(meta()), s=raw(meta()))
    text = (at / ALLOWLIST).read_text().splitlines()[0] + "\n" + bad.format(sha=hashlib.sha256(raw(meta())).hexdigest()) + "\n"
    (at / ALLOWLIST).write_bytes(text.encode(errors="surrogateescape"))
    with watching(monkeypatch) as seen:
        assert refusal(at, ["ok.jsonl"], [AURORA]) == ("bad_allowlist", "")
    assert opened(seen) == [ALLOWLIST]


def test_a_line_for_another_file_is_checked_only_for_its_form(tmp_path):
    """That file is not opened, so nobody notices that it is gone until it is asked for."""
    at = folder(tmp_path / "samples", s=raw(meta(), sent("one")))
    with (at / ALLOWLIST).open("a") as f:
        f.write("0" * 64 + f"\tgone.jsonl\t{BOREALIS}\n\n")
    assert texts(inventory(at, ["s.jsonl"], [AURORA])[0]) == [(2, "submitted", "one")]
    assert inventory(at, ["gone.jsonl"], [AURORA]) == [codex_sessions.Session("gone.jsonl", refused="project_not_selected")]
    assert refusal(at, ["gone.jsonl"], [BOREALIS]) == ("unreadable", "gone.jsonl")


def test_the_list_itself_is_no_session(monkeypatch):
    with watching(monkeypatch) as seen:
        assert refusal(SAMPLES, ["aurora.jsonl", ALLOWLIST], [AURORA]) == ("not_listed", ALLOWLIST)
    assert opened(seen) == [ALLOWLIST]


@pytest.mark.parametrize("name", ["../secret.jsonl", "/etc/hosts", "sub/s.jsonl", "./s.jsonl", "..", ".", "", "s.jsonl\0"])
def test_a_name_that_leaves_the_folder_opens_nothing(tmp_path, monkeypatch, name):
    at = folder(tmp_path / "samples", s=raw(meta()))
    (tmp_path / "secret.jsonl").write_bytes(raw(meta()))
    with watching(monkeypatch) as seen:
        assert refusal(at, ["s.jsonl", name], [AURORA]) == ("not_a_name", name)
    assert seen == []


@pytest.mark.parametrize("project", ["/", "", "aurora", "/synthetic/../aurora", "~"])
def test_a_project_that_selects_too_much_opens_nothing(tmp_path, monkeypatch, project):
    at = folder(tmp_path / "samples", s=raw(meta()))
    with watching(monkeypatch) as seen:
        assert refusal(at, ["s.jsonl"], [AURORA, project]) == ("bad_project", project)
    assert seen == []


def test_nothing_selected_is_not_everything(tmp_path):
    at = folder(tmp_path / "samples", s=raw(meta()))
    assert refusal(at, [], [AURORA]) == refusal(at, ["s.jsonl"], []) == ("no_selection", "")


def test_a_folder_without_the_list_is_not_read(tmp_path, monkeypatch):
    at = folder(tmp_path / "sessions", s=raw(meta()))
    (at / ALLOWLIST).unlink()
    with watching(monkeypatch) as seen:
        assert refusal(at, ["s.jsonl"], [AURORA]) == ("no_allowlist", "")
    assert seen == [("open", str(at)), ("open", ALLOWLIST)]
    assert refusal(tmp_path / "gone", ["s.jsonl"], [AURORA]) == ("unreadable_folder", "")


def test_a_file_that_is_not_listed_is_not_opened(tmp_path, monkeypatch):
    at = folder(tmp_path / "samples", s=raw(meta()))
    (at / "new.jsonl").write_bytes(raw(meta()))
    with watching(monkeypatch) as seen:
        assert refusal(at, ["s.jsonl", "new.jsonl"], [AURORA]) == ("not_listed", "new.jsonl")
    assert ("open", "new.jsonl") not in seen and ("open", "s.jsonl") not in seen


def test_other_bytes_under_a_listed_name_are_not_parsed(tmp_path, monkeypatch):
    at = folder(tmp_path / "samples", ok=raw(meta()), s=raw(meta()))
    (at / "s.jsonl").write_bytes(raw(meta(), sent("added later")))
    with watching(monkeypatch) as seen:
        assert refusal(at, ["ok.jsonl", "s.jsonl"], [AURORA]) == ("other_bytes", "s.jsonl")
    assert ("parse", None) not in seen


@pytest.mark.parametrize("how,reason", [("symlink", "unreadable"), ("link", "not_a_plain_file"), ("fifo", "not_a_plain_file"),
                                        ("folder", "not_a_plain_file"), ("missing", "unreadable")])
def test_a_listed_name_must_be_a_plain_file_of_this_folder(tmp_path, monkeypatch, how, reason):
    at = folder(tmp_path / "samples", s=raw(meta()))
    outside = tmp_path / "outside.jsonl"
    (at / "s.jsonl").rename(outside)          # the same bytes, so only the kind of file can stop it
    {"symlink": lambda: (at / "s.jsonl").symlink_to(outside), "link": lambda: os.link(outside, at / "s.jsonl"),
     "fifo": lambda: os.mkfifo(at / "s.jsonl"), "folder": (at / "s.jsonl").mkdir, "missing": lambda: None}[how]()
    with watching(monkeypatch) as seen:
        assert refusal(at, ["s.jsonl"], [AURORA]) == (reason, "s.jsonl")
    assert ("parse", None) not in seen


def test_the_folder_itself_may_not_be_a_link(tmp_path):
    at = folder(tmp_path / "samples", s=raw(meta()))
    (tmp_path / "other").symlink_to(at)
    assert refusal(tmp_path / "other", ["s.jsonl"], [AURORA]) == ("unreadable_folder", "")
    assert inventory(at, ["s.jsonl"], [AURORA])[0].project == AURORA


# ───────────── projects ─────────────

@pytest.mark.parametrize("cwd", [BOREALIS, "/synthetic/aurora-old", "/synthetic/aurora/../borealis", "/synthetic", "synthetic/aurora", "", None, 7, [AURORA]])
def test_a_session_of_another_project_is_refused_at_its_first_line(tmp_path, monkeypatch, cwd):
    """The list names the selected project, wrongly: the content decides once more."""
    at = folder(tmp_path / "samples", s=raw(meta(cwd), message("SECRET"), turn(), message("SECRET")))
    with watching(monkeypatch) as seen:
        s, = inventory(at, ["s.jsonl"], [AURORA])
    assert s == codex_sessions.Session("s.jsonl", refused="project_not_selected")
    assert seen.count(("parse", None)) == 1


def test_the_narrowest_selected_project_counts(tmp_path):
    s = one(tmp_path, meta(f"{AURORA}/docs"), turn(f"{AURORA}/web/src"), projects=(AURORA, f"{AURORA}/web"))
    assert [(e.project, e.cwd) for e in s.events] == [(AURORA, f"{AURORA}/docs"), (f"{AURORA}/web", f"{AURORA}/web/src")]


def test_a_folder_inside_the_project_is_not_shown_as_the_project():
    s, = inventory(SAMPLES, ["borealis.jsonl"], [BOREALIS])
    assert (s.events[0].project, s.events[0].cwd) == (BOREALIS, f"{BOREALIS}/tools")
    assert {(e.project, e.scope, e.cwd) for e in s.events[1:]} == {(BOREALIS, 1, None)}       # line 1 has the folder


def test_only_the_working_folder_selects(tmp_path):
    e = one(tmp_path, meta(), line("turn_context", {"cwd": AURORA, "workspace_roots": [BOREALIS]})).events[1]
    assert (e.project, e.unmapped) == (AURORA, 1) and BOREALIS not in repr(e)
    s = one(tmp_path, meta(), line("turn_context", {"cwd": BOREALIS, "workspace_roots": [AURORA]}), sent("SECRET"))
    assert [r.line for r in s.references] == [2, 3] and "SECRET" not in repr(s)


def test_leaving_the_project_leaves_references_until_it_returns(tmp_path):
    """The list does not mention the second project, so the file was opened. Its lines still stay out."""
    s = one(tmp_path, meta(), sent("one"), turn(BOREALIS), sent("SECRET"), message("SECRET"), turn(), sent("two"))
    assert [(r.line, r.reason) for r in s.references] == [(n, "project_not_selected") for n in (3, 4, 5)]
    assert [p.text for e in s.events for p in e.parts] == ["one", "two"] and "SECRET" not in repr(s)


@pytest.mark.parametrize("change", [
    line("turn_context", {"type": "new", "cwd": BOREALIS}),         # a form nobody has seen still changes the project
    line("turn_context", {}),
    line("turn_context", "SECRET"),
])
def test_a_change_of_project_that_cannot_be_read_closes_it(tmp_path, change):
    s = one(tmp_path, meta(), change, sent("SECRET"), turn(), sent("two"))
    assert [r.line for r in s.references] == [2, 3] and [e.at.line for e in s.events] == [1, 4, 5] and "SECRET" not in repr(s)


@pytest.mark.parametrize("first,second", [(None, None), (None, "s-1"), ("s-1", None), ("s-1", " "), ("s-1", 7), ("s-1", "s-2")])
def test_a_missing_id_does_not_continue_a_session(tmp_path, first, second):
    s = one(tmp_path, meta(id_=first), sent("one"), meta(id_=second), sent("SECRET"), turn(), sent("SECRET"))
    assert texts(s) == [(2, "submitted", "one")] and "SECRET" not in repr(s)
    assert [(r.line, r.reason) for r in s.references] == [(n, "other_session") for n in (3, 4, 5, 6)]


def test_lines_of_another_session_are_left_to_the_lineage_story(tmp_path):
    again = one(tmp_path, meta(), meta(), sent("one"))
    assert [e.kind for e in again.events] == ["session", "session", "submitted"] and not again.references
    for other, reason in ((meta(id_="s-0"), "other_session"), (b'{"type":"session_meta","payload":{"id":"s-\n', "unknown_scope")):
        s = one(tmp_path, meta(), other, turn(), sent("SECRET"))        # the cut line does not show that it is another one
        assert [e.at.line for e in s.events] == [1] and [r.line for r in s.references] == [2, 3, 4]
        assert s.references[-1].reason == reason and "SECRET" not in repr(s)


# ───────────── damaged values: exactly as written, or missing ─────────────

BROKEN = ["\x00", "\ud800", "\udfff"]        # real characters: json.dumps writes each as an escape, and json.loads gives it back


@pytest.mark.parametrize("bad", BROKEN)
def test_a_damaged_id_is_no_session(tmp_path, bad):
    for first, second in (("s-1", f"s-{bad}1"), (f"s-{bad}1", "s-1"), (f"s-{bad}1", f"s-{bad}1"), ("s-\ufffd1", f"s-{bad}1"), ("s-\ud8001", "s-\udfff1")):
        s = one(tmp_path, meta(id_=first), sent("one"), meta(id_=second), sent("other"), turn(), sent("other"))
        assert texts(s) == [(2, "submitted", "one")] and "other" not in repr(s.events)
        assert [(r.line, r.reason) for r in s.references] == [(n, "other_session") for n in (3, 4, 5, 6)]
        assert (s.session, s.missing) == ((first, ()) if first in ("s-1", "s-\ufffd1") else (None, ("session",)))


def test_a_replacement_character_in_the_file_is_an_ordinary_one(tmp_path):
    s = one(tmp_path, meta(id_="s-\ufffd"), meta(id_="s-\ufffd"), turn(f"{AURORA}/\ufffd"), sent("one"))
    assert (s.session, s.events[2].cwd, texts(s)) == ("s-\ufffd", f"{AURORA}/\ufffd", [(4, "submitted", "one")]) and not s.references


@pytest.mark.parametrize("bad", BROKEN)
@pytest.mark.parametrize("cwd", ["/synthetic/au{}rora", "/synthetic/aurora{}", "{}/synthetic/aurora", "/synthetic/aurora/la{}mps"])
def test_a_damaged_folder_is_no_project(tmp_path, bad, cwd):
    s = one(tmp_path, meta(), turn(cwd.format(bad)), sent("SECRET"), turn(), sent("two"))
    assert [(r.line, r.reason) for r in s.references] == [(2, "project_not_selected"), (3, "project_not_selected")]
    assert texts(s) == [(5, "submitted", "two")] and "SECRET" not in repr(s)
    assert one(tmp_path, meta(cwd.format(bad)), sent("SECRET")) == codex_sessions.Session("s.jsonl", refused="project_not_selected")


@pytest.mark.parametrize("bad", BROKEN)
def test_a_damaged_role_releases_no_text(tmp_path, bad):
    for role in (f"us{bad}er", f"user{bad}", f"assist{bad}ant"):
        e = one(tmp_path, meta(), message("SECRET", role=role)).events[1]
        assert (e.role, e.parts, e.unmapped, e.missing) == (None, (), 1, ("role",)) and "SECRET" not in repr(e)


@pytest.mark.parametrize("bad", BROKEN)
def test_a_damaged_type_is_an_unknown_event(tmp_path, bad):
    damaged = [line(f"event_{bad}msg", {"type": "user_message", "message": "SECRET"}), line("event_msg", {"type": f"user_{bad}message", "message": "SECRET"}),
               line("event_msg", {f"ty{bad}pe": "user_message", "message": "SECRET"}), line("event_msg", {"type": "user_message", f"mess{bad}age": "SECRET"}),
               line("response_item", {"type": "message", "role": "user", "content": [{"type": f"input_{bad}text", "text": "SECRET"}]})]
    s = one(tmp_path, meta(), damaged[0], meta(), *damaged[1:], sent("two"))        # after a damaged type of the line itself only the id reopens
    assert [(r.line, r.reason) for r in s.references] == [(n, "unknown_event") for n in (2, 4, 5)]
    assert [(e.at.line, e.unmapped, "text" in e.missing) for e in s.events[2:]] == [(6, 1, True), (7, 1, True), (8, 0, False)]
    assert texts(s) == [(8, "submitted", "two")] and "SECRET" not in repr(s)
    assert one(tmp_path, line(f"session_{bad}meta", {"id": "s-1", "cwd": AURORA}), sent("SECRET")).refused == "unknown_format"


@pytest.mark.parametrize("bad", BROKEN)
def test_a_damaged_call_or_time_is_missing(tmp_path, bad):
    call = {"type": "function_call", "name": f"sh{bad}ell", "call_id": f"call-{bad}1"}
    e = one(tmp_path, meta(), line("response_item", call, at=f"2026-12-07{bad}10:00:00+01:00")).events[1]
    assert (e.time, e.t_event_ms, e.tz_offset_min, e.tool, e.call_id, e.unmapped) == (None, None, None, None, None, 0)
    assert e.missing == ("time", "t_event_ms", "tz_offset_min", "tool", "call_id")


def test_only_a_text_is_cleaned(tmp_path):
    s = one(tmp_path, meta(), sent("a\x00b \ud800 \ufffd \U0001f600"), message("a\x00b", "\x00"))
    assert texts(s) == [(2, "submitted", "ab \ufffd \ufffd \U0001f600"), (3, "message", "ab")] and s.events[2].unmapped == 1
    deep = b'{"type":"event_msg","payload":{"type":"user_message","message":' + b"[" * 5000 + b"]" * 5000 + b"}}\n"      # too deep to clean
    s = one(tmp_path, meta(), deep, meta(), sent("two"))        # Python 3.11 cannot even read it, and then it may have been any line
    assert texts(s) == [(4, "submitted", "two")]


# ───────────── which lines change the project ─────────────

@pytest.mark.parametrize("payload", ["session_meta", "turn_context", ["session_meta"], None, {"type": "session_meta", "cwd": BOREALIS, "id": "s-2"}])
@pytest.mark.parametrize("type_", ["other", "event_msg", "response_item", "session_meta_note"])
def test_a_line_of_another_type_changes_nothing(tmp_path, type_, payload):
    """What a readable line mentions is not what it is."""
    s = one(tmp_path, meta(), line(type_, payload), sent("visible"))
    assert texts(s) == [(3, "submitted", "visible")] and [(r.line, r.reason) for r in s.references] == [(2, "unknown_event")]


@pytest.mark.parametrize("change,session", [
    (line("turn_context", "session_meta"), False),          # the type decides, not what else is in the line
    (line("session_meta", "SECRET"), True),
    (b'{"type":"turn\\u005fcontext","payload":"SECRET"}\n', False),       # the same name, written with an escape
    (b'{"type":"session\\u005fmeta","payload":"SECRET"}\n', True),
])
def test_a_line_that_may_have_changed_the_project_closes_it(tmp_path, change, session):
    """All of these are JSON. A possible turn_context closes until the next readable one, a possible session_meta for good."""
    s = one(tmp_path, meta(), sent("one"), change, sent("SECRET"), turn(), sent("two"))
    assert texts(s) == [(2, "submitted", "one"), (6, "submitted", "two")][:1 if session else 2] and "SECRET" not in repr(s)
    assert [r.line for r in s.references] == ([3, 4, 5, 6] if session else [3, 4])
    assert s.references[1].reason == ("other_session" if session else "project_not_selected")


NO_TYPE = [         # no readable type of their own. Some mention a type and some do not: that makes no difference
    *[line(f"{a}_{bad}{b}", {"cwd": BOREALIS, "id": "s-1"}) for bad in BROKEN for a, b in (("turn", "context"), ("session", "meta"), ("event", "msg"))],
    line(["turn_context"], {"cwd": BOREALIS}),
    line(["UNKNOWN"], {}),
    {"kind": "session_meta", "payload": {"cwd": BOREALIS}},
    {"kind": "UNKNOWN"},
    b'["turn_context",{"cwd":"/synthetic/borealis"}]\n',
    b'["UNKNOWN"]\n',
    b'"turn_context"\n',
    b'null\n',
    b'{"UNKNOWN":\n',
    b'{"type":"turn_context"\n',                # from here on none is JSON, or `type` is repeated. What such a line begins as shows nothing
    b'{"type":"turn_context","payload":{"cwd":"/synthetic/bor\n',
    b'{"type":"turn_context","payload":{"cwd":"/synthetic/bor\\ud8zz"}}\n',         # no valid escape
    b'{"type":"turn\\u005fcontext","payload":{"cwd":"/synthetic/bor\n',
    b'{"type":"session_meta","payload":{"id":"s-\n',
    b'{"type":"session\\u005fmeta","payload":{"id":"s-1","cwd":"/synthetic/aurora\n',
    b'"type":"turn_context","payload":{"cwd":"/synthetic/borealis"}}\n',            # the beginning is missing
    b'{"note":{"type":"turn_context","payload":{"cwd":"/synthetic/borealis"}}\n',       # the type of something else
    b'{"type":"session_\\u0000meta","payload":{"id":"s-\n',
    b'{"type":"turn_\x00context","payload":{"cwd":"/synthetic/borealis"}}\n',
    b'{"type":"turn_\xffcontext","payload":{"cwd":"/synthetic/borealis"}}\n',
    b'{"type":"event_msg","type":"turn_context","payload":{"cwd":"/synthetic/bor\n',
    b'{"type":"event_msg","type":["turn_context"],"payload":{"cwd":"/synthetic/borealis"}}\n',
    b'{"type":"turn_\\u0000context","type":"event_msg","payload":{"cwd":"/synthetic/borealis"}}\n',
]


def closed_until_the_id(tmp_path: Path, change: dict | bytes, projects: tuple = (AURORA,)) -> None:
    """A turn_context names a project but no session, so it does not reopen. The same id does, another one closes for good."""
    s = one(tmp_path, meta(), sent("one"), change, sent("SECRET"), turn(), sent("SECRET"), meta(), sent("two"), projects=projects)
    assert texts(s) == [(2, "submitted", "one"), (8, "submitted", "two")] and s.events[-1].scope == 7
    assert s.references[0].line == 3 and [(r.line, r.reason) for r in s.references[1:]] == [(n, "unknown_scope") for n in (4, 5, 6)]
    assert "SECRET" not in repr(s) and BOREALIS not in repr(s)
    for other in ("s-2", None):
        s = one(tmp_path, meta(), change, meta(id_=other), turn(), sent("SECRET"), meta(), sent("SECRET"), projects=projects)
        assert [e.at.line for e in s.events] == [1] and s.references[-1].reason == "other_session" and "SECRET" not in repr(s)


@pytest.mark.parametrize("change", NO_TYPE)
def test_a_line_without_a_readable_type_may_have_been_any(tmp_path, change):
    closed_until_the_id(tmp_path, change)


QUOTES = ["nothing", "session_meta", "turn_context", '\\"type\\":\\"session_meta\\"',
          '{\\"type\\":\\"turn_context\\",\\"payload\\":{\\"cwd\\":\\"/synthetic/borealis\\"}}']       # as they stand inside a JSON text


@pytest.mark.parametrize("quote", QUOTES)
@pytest.mark.parametrize("damaged", [
    b'{"timestamp":"2026-12-07T10:00:00Z","type":"event_msg","payload":{"type":"user_message","message":"QUOTE\n',
    b'{"type":"response_item","payload":{"type":"function_call_output","call_id":"call-1","output":"QUOTE" BROKEN}}\n',
    b'{"type":"event_msg","payload":{"type":"agent_message","message":"QUOTE\xff"}}\n',
    b'{"note":"QUOTE\n',
    b'{"timestamp": "2026-12-07T10:00:00Z", "type": "turn_context", "payload": {"id": "s-1", "cwd": "/synthetic/borealis", "note": "QUOTE\n',
    b'{"timestamp": "2026-12-07T10:00:00Z", "type": "session_meta", "payload": {"id": "s-1", "cwd": "/synthetic/borealis", "note": "QUOTE\n',
])
def test_a_quote_in_a_damaged_line_decides_nothing(tmp_path, damaged, quote):
    """The same outcome, whatever the line begins as and whatever the text says."""
    closed_until_the_id(tmp_path, damaged.replace(b"QUOTE", quote.encode()))


@pytest.mark.parametrize("quote", QUOTES)
def test_a_quote_in_a_readable_line_closes_nothing(tmp_path, quote):
    s = one(tmp_path, meta(), sent(quote), line("other", {"note": quote}), sent("two"))
    assert texts(s) == [(2, "submitted", quote), (4, "submitted", "two")] and [(r.line, r.reason) for r in s.references] == [(3, "unknown_event")]


@pytest.mark.parametrize("hidden", [turn(BOREALIS), meta(BOREALIS, "s-2"), meta(AURORA, "s-2")])
@pytest.mark.parametrize("cut", [b'{"type":"event_msg","payload":', b'{"type":"event_msg","payload":{"type":"user_message","message":"hal',
                                 b'{"type":"other","payload":{"note":', b'{"ty', b'{"type":"turn_context","payload":',
                                 b'{"type":"turn_context","payload":{"cwd":"/synthetic/aur', b'{"type":"session_meta","payload":',
                                 raw(turn())[:-1], raw(meta())[:-1]])           # the last two are whole, only the line break is missing
def test_a_line_that_hides_behind_a_cut_one_leaks_nothing(tmp_path, cut, hidden):
    """The program stopped within a line and went on without a line break. The beginning looks harmless, and the project has changed."""
    for projects in ((AURORA,), (AURORA, BOREALIS)):
        closed_until_the_id(tmp_path, cut + raw(hidden), projects)


HIDDEN_SESSION = b'{"type":"turn_context","payload":' + raw(meta(AURORA, "s-2"))         # one line: cut, and another session begins behind it


def test_a_turn_does_not_show_whose_it_is(tmp_path):
    """The turn_context after the damage is valid and names the selected project. It may still be the other session's."""
    s = one(tmp_path, meta(), sent("one"), HIDDEN_SESSION, turn(), sent("two"))
    assert (s.session, texts(s)) == ("s-1", [(2, "submitted", "one")]) and "two" not in repr(s) and "s-2" not in repr(s)
    assert [(r.line, r.reason) for r in s.references] == [(3, "not_json"), (4, "unknown_scope"), (5, "unknown_scope")]
    s = one(tmp_path, meta(), sent("one"), HIDDEN_SESSION, turn(), sent("two"), meta(), sent("three"))
    assert texts(s) == [(2, "submitted", "one"), (7, "submitted", "three")] and "two" not in repr(s) and "s-2" not in repr(s)


def test_after_damage_both_the_id_and_the_project_must_be_clear(tmp_path):
    s = one(tmp_path, meta(), HIDDEN_SESSION, meta(BOREALIS), sent("SECRET"), turn(), sent("two"))       # the id first, the project later
    assert texts(s) == [(6, "submitted", "two")] and "SECRET" not in repr(s) and BOREALIS not in repr(s)
    assert [(r.line, r.reason) for r in s.references] == [(2, "not_json"), (3, "project_not_selected"), (4, "project_not_selected")]
    unclear = b'{"type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/aurora","cwd":"/synthetic/aurora"}}\n'
    s = one(tmp_path, meta(), HIDDEN_SESSION, unclear, turn(), sent("SECRET"), meta(), sent("two"))
    assert texts(s) == [(7, "submitted", "two")] and "SECRET" not in repr(s)
    assert [(r.line, r.reason) for r in s.references] == [(2, "not_json"), (3, "repeated_field"), (4, "unknown_scope"), (5, "unknown_scope")]


# ───────────── a field that is there twice: no value is chosen ─────────────

TWO_FOLDERS = b'{"type":"turn_context","payload":{"cwd":"/synthetic/borealis","cwd":"/synthetic/aurora"}}\n'


@pytest.mark.parametrize("bad", [
    b'{"type":"response_item","payload":{"type":"message","role":"developer","role":"user","content":[{"type":"input_text","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"message","role":"user","role":"developer","content":[{"type":"input_text","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"message","role":"user","role":"user","content":[{"type":"input_text","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"message","role":"developer","r\\u006fle":"user","content":[{"type":"input_text","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"reasoning","type":"message","role":"user","content":[{"type":"input_text","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"SECRET","text":"SECRET"}]}}\n',
    b'{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"SECRET","note":{"a":1,"a":2}}]}}\n',
    b'{"type":"response_item","payload":{"type":"function_call","name":"SECRET","name":"shell","call_id":"call-1"}}\n',
    b'{"type":"response_item","type":"event_msg","payload":{"type":"user_message","message":"SECRET"}}\n',
    b'{"type":"event_msg","payload":{"type":"token_count"},"payload":{"type":"user_message","message":"SECRET"}}\n',
    b'{"timestamp":"SECRET","timestamp":"2026-12-07T10:00:00Z","type":"event_msg","payload":{"type":"user_message","message":"SECRET"}}\n',
    b'{"type":"other","payload":{"type":"session_meta","type":"turn_context","cwd":"/synthetic/borealis"}}\n',       # it only mentions them
    b'{"type":"other","type":"event_msg","payload":{"type":"user_message","message":"SECRET session_meta turn_context"}}\n',
])
def test_a_repeated_field_leaves_only_a_reference(tmp_path, bad):
    s = one(tmp_path, meta(), sent("one"), bad, sent("two"))
    assert texts(s) == [(2, "submitted", "one"), (4, "submitted", "two")] and "SECRET" not in repr(s)
    assert [(r.line, r.length, r.reason) for r in s.references] == [(3, len(bad), "repeated_field")]


@pytest.mark.parametrize("change,session", [
    (TWO_FOLDERS, False),
    (b'{"type":"turn_context","payload":{"cwd":"/synthetic/aurora","cwd":"/synthetic/borealis"}}\n', False),
    (b'{"type":"turn_context","payload":{"cwd":"/synthetic/aurora","cwd":"/synthetic/aurora"}}\n', False),
    (b'{"type":"turn_context","payload":{"cwd":"/synthetic/borealis","\\u0063wd":"/synthetic/aurora"}}\n', False),
    (b'{"type":"turn_context","payload":{"cwd":"/synthetic/borealis"},"payload":{"cwd":"/synthetic/aurora"}}\n', False),
    (b'{"type":"turn_context","payload":{"cwd":"/synthetic/aurora","policy":{"roots":[{"path":"a","path":"b"}]}}}\n', False),
    (b'{"type":"turn_context","type":"event_msg","payload":{"type":"user_message","message":"SECRET"}}\n', False),
    (b'{"type":"event_msg","type":"turn_context","payload":{"cwd":"/synthetic/aurora"}}\n', False),
    (b'{"type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/borealis","cwd":"/synthetic/aurora"}}\n', False),      # the id is clear
    (b'{"type":"session_meta","payload":{"id":"s-2","cwd":"/synthetic/borealis","cwd":"/synthetic/aurora"}}\n', True),
    (b'{"type":"session_meta","payload":{"id":"s-2","id":"s-1","cwd":"/synthetic/aurora"}}\n', True),
    (b'{"type":"session_meta","payload":{"id":"s-2"},"payload":{"id":"s-1","cwd":"/synthetic/aurora"}}\n', True),
    (b'{"type":"session_meta","type":"event_msg","payload":{"type":"user_message","message":"SECRET"}}\n', True),
    (b'{"type":"turn_context","type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/aurora"}}\n', True),
])
def test_a_repeated_field_closes_what_the_line_may_have_changed(tmp_path, change, session):
    """The project until the next clear line. The session for good, as after any session_meta that does not show the same id."""
    s = one(tmp_path, meta(), sent("one"), change, sent("other-project"), turn(), sent("two"))
    assert texts(s) == [(2, "submitted", "one"), (6, "submitted", "two")][:1 if session else 2]
    assert [(r.line, r.reason) for r in s.references] == [(3, "repeated_field"), *([(n, "other_session") for n in (4, 5, 6)] if session
                                                                                  else [(4, "project_not_selected")])]
    assert not any(word in repr(s) for word in ("other-project", "SECRET", BOREALIS))


def test_only_a_clear_line_opens_the_project_again(tmp_path):
    for projects in ((AURORA,), (AURORA, BOREALIS)):         # selecting both does not tell which one it is
        s = one(tmp_path, meta(), TWO_FOLDERS, sent("SECRET"), TWO_FOLDERS, message("SECRET"), meta(), sent("two"), projects=projects)
        assert [(e.at.line, e.scope, e.project) for e in s.events] == [(1, 1, AURORA), (6, 6, AURORA), (7, 6, AURORA)] and "SECRET" not in repr(s)
        assert [(r.line, r.reason) for r in s.references] == [
            (2, "repeated_field"), (3, "project_not_selected"), (4, "repeated_field"), (5, "project_not_selected")]


@pytest.mark.parametrize("first", [
    b'{"type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/borealis","cwd":"/synthetic/aurora"}}\n',
    b'{"type":"session_meta","payload":{"id":"s-2","id":"s-1","cwd":"/synthetic/aurora"}}\n',
    b'{"type":"event_msg","type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/aurora"}}\n',
    b'{"type":"session_meta","payload":{"id":"s-1","cwd":"/synthetic/aurora","git":{"branch":"a","branch":"b"}}}\n',
])
def test_a_repeated_field_in_the_first_line_refuses_the_file(tmp_path, monkeypatch, first):
    at = folder(tmp_path / "samples", s=raw(first, sent("SECRET"), turn(), sent("SECRET")))
    with watching(monkeypatch) as seen:
        assert inventory(at, ["s.jsonl"], [AURORA]) == [codex_sessions.Session("s.jsonl", refused="unknown_format")]
    assert seen.count(("parse", None)) == 1


def test_the_same_name_in_two_objects_is_not_repeated(tmp_path):
    s = one(tmp_path, meta(), line("turn_context", {"cwd": AURORA, "before": {"cwd": BOREALIS}, "roots": [{"path": "a"}, {"path": "b"}]}),
            sent('{"cwd":"a","cwd":"b"}'))
    assert texts(s) == [(3, "submitted", '{"cwd":"a","cwd":"b"}')] and not s.references      # JSON inside a text is a text
    assert (s.events[1].cwd, s.events[1].unmapped) == (AURORA, 2)


# ───────────── whose words ─────────────

TWICE = {        # the same text in two lines, and the `scope` of each. No line shows that they are one message
    "another project": ([meta(), message("go"), turn(BOREALIS), sent("go")], [1, 3]),
    "another turn": ([meta(), turn(), message("go"), turn(), sent("go")], [2, 4]),
    "the same session again": ([meta(), message("go"), meta(), sent("go")], [1, 3]),
    "the same turn": ([meta(), turn(), message("go"), sent("go")], [2, 2]),
    "the other way round": ([meta(), turn(), sent("go"), message("go")], [2, 2]),
    "sent again": ([meta(), message("go"), sent("go"), sent("go")], [1, 1, 1]),
}


@pytest.mark.parametrize("lines,scopes", TWICE.values(), ids=TWICE)
def test_equal_texts_stay_separate_observations(tmp_path, lines, scopes):
    s = one(tmp_path, *lines, projects=(AURORA, BOREALIS))
    kinds = {"message": "message", "user_message": "submitted"}
    assert texts(s) == [(n, kinds[x["payload"]["type"]], "go") for n, x in enumerate(lines, 1) if x["payload"].get("type") in kinds]
    assert [e.scope for e in s.events if e.parts] == scopes and not s.references
    for n in range(1, len(lines)):          # each line is what it is without the ones after it
        assert one(tmp_path, *lines[:n], projects=(AURORA, BOREALIS)).events == s.events[:n]


def test_equal_texts_across_an_unselected_project(tmp_path):
    s = one(tmp_path, meta(), message("go"), turn(BOREALIS), sent("go"), turn(), sent("go"))
    assert texts(s) == [(2, "message", "go"), (6, "submitted", "go")]
    assert [(e.scope, e.project) for e in s.events if e.parts] == [(1, AURORA), (5, AURORA)]
    assert [(r.line, r.reason) for r in s.references] == [(3, "project_not_selected"), (4, "project_not_selected")]


def test_later_lines_change_nothing_about_earlier_ones(tmp_path):
    for name in FILES[:4]:
        lines = (SAMPLES / name).read_bytes().splitlines(keepends=True)
        whole = one(tmp_path, *lines, projects=(AURORA, BOREALIS))
        for n in range(1, len(lines)):
            s = one(tmp_path, *lines[:n], projects=(AURORA, BOREALIS))
            assert s.events == tuple(e for e in whole.events if e.at.line <= n) and s.references == tuple(r for r in whole.references if r.line <= n)


def test_sent_is_not_written(tmp_path):
    """A paste that the program has written out looks like typing, so neither is called the user's own."""
    typed, pasted = one(tmp_path, meta(), sent("Fix the lamp"), sent("Dear all,\nthe lamp is blue.\nDana")).events[1:]
    for e in (typed, pasted):
        assert (e.kind, e.role, marked(e), e.missing) == ("submitted", "user", [], ("author",))


def test_a_text_is_sent_only_where_a_line_says_so(tmp_path):
    s = one(tmp_path, meta(), message("# Rules of the folder", "Fix it", "> Dana: fix it"), sent("Fix it"))
    assert [(e.kind, len(e.parts), marked(e)) for e in s.events[1:]] == [("message", 3, [("quote", "> Dana: fix it")]), ("submitted", 1, [])]


def test_an_assistant_text_shows_nothing_about_the_user(tmp_path):
    s = one(tmp_path, meta(), message("> Send it", role="assistant"), shown("> Send it"))
    assert [(e.kind, e.role, marked(e), e.missing) for e in s.events[1:]] == [("message", "assistant", [], ("author",)), ("shown", "assistant", [], ("author",))]


@pytest.mark.parametrize("text,marks", [
    ("plain", []),
    ("a > b, `code`, and \"words of Dana\"", []),           # nothing is guessed from other signs
    ("> only a quote", [("quote", "> only a quote")]),
    ("a\n> b\nc", [("quote", "> b\n")]),
    ("```\nnever closed\n> x", [("code", "```\nnever closed\n> x")]),
    ("[Pasted Content 3 chars] #2", [("paste", "[Pasted Content 3 chars] #2")]),
    ("[Pasted Content many chars]", []),
    ("> [Pasted Content 3 chars]\nmine", [("quote", "> [Pasted Content 3 chars]\n"), ("paste", "[Pasted Content 3 chars]")]),
    ("[Pasted Content 3 chars]> mine", [("paste", "[Pasted Content 3 chars]")]),            # the line does not start with `>`
    ("[Pasted Content 3 chars]```\nmine", [("paste", "[Pasted Content 3 chars]")]),
    ("引用：\n> 甲说的\n我说的 😀", [("quote", "> 甲说的\n")]),
])
def test_each_kind_of_mark_is_found_on_its_own(tmp_path, text, marks):
    s = one(tmp_path, meta(), sent(text), message(text))
    assert [marked(e) for e in s.events[1:]] == [marks, marks]          # the same, whichever line holds the text
    assert all(("pasted_text" in e.missing) == ("paste" in dict(marks)) and "author" in e.missing for e in s.events[1:])


@pytest.mark.parametrize("text", ["\u2028> x", "a\x00b\ud800c", "> \ud800[Pasted Content 3 chars]\x00"])
def test_marks_fit_the_text_that_is_given(tmp_path, text):
    part = one(tmp_path, meta(), sent(text)).events[1].parts[0]
    assert all(isinstance(m, Mark) and 0 <= m.start < m.end <= len(part.text) for m in part.marks)
    part.text.encode()


def test_odd_values_are_missing_not_guessed(tmp_path):
    s = one(tmp_path, meta(), line("response_item", {"type": "message", "role": ["user"], "content": "x"}, at=None),
            line("event_msg", {"type": "user_message", "message": " "}), line("event_msg", {"type": "user_message"}),
            line("response_item", {"type": "function_call", "name": 5, "call_id": ""}, at="yesterday"), b"[" * 200_000 + b"]" * 200_000 + b"\n")
    assert [(e.unmapped, e.missing) for e in s.events[1:]] == [
        (0, ("time", "t_event_ms", "tz_offset_min", "role", "text")), (1, ("text",)), (0, ("text",)), (0, ("t_event_ms", "tz_offset_min", "tool", "call_id"))]
    assert [r.reason for r in s.references] == ["not_json"]


def test_what_is_not_taken_from_a_known_line_is_counted(tmp_path):
    e = one(tmp_path, meta(), {**line("turn_context", {"cwd": AURORA, "model": "SECRET"}), "SECRET": "SECRET"}).events[1]
    assert e.unmapped == 2 and "SECRET" not in repr(e)


def test_the_inner_type_counts_where_it_decides_nothing(tmp_path):
    s = one(tmp_path, line("session_meta", {"id": "s-1", "cwd": AURORA, "type": "SECRET"}), line("turn_context", {"cwd": AURORA, "type": "SECRET"}),
            turn(), sent("one"))
    assert [(e.kind, e.unmapped) for e in s.events] == [("session", 1), ("turn", 1), ("turn", 0), ("submitted", 0)] and "SECRET" not in repr(s)


@pytest.mark.parametrize("role,texts_,unmapped", [("user", ["a", "b"], 5), ("assistant", ["a", "b"], 5), ("developer", [], 4), (None, [], 4)])
def test_what_is_not_taken_from_a_part_is_counted(tmp_path, role, texts_, unmapped):
    """Three extra fields next to a text and two parts that hold none. If no text is taken, each of the four parts counts as one."""
    content = [{"type": "input_text", "text": "a", "SECRET": 1, "te\x00xt": "SECRET", "note": {"SECRET": ["SECRET"]}}, {"type": "output_text", "text": "b"},
               {"type": "input_image", "image_url": "SECRET", "detail": "SECRET"}, "SECRET"]
    e = one(tmp_path, meta(), line("response_item", {"type": "message", "role": role, "content": content})).events[1]
    assert ([p.text for p in e.parts], e.unmapped) == (texts_, unmapped) and "SECRET" not in repr(e)
