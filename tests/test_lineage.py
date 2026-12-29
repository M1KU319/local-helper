"""What an output was made from (local_helper/lineage.py), without a database: python -m pytest --noconftest tests/test_lineage.py

The ledger here is a stand-in that answers the module's own queries from lists. It shows what the module concludes from the rows, not that the
SQL is right: tests/test_lineage_archive.py runs the same cases against PostgreSQL. All data is synthetic."""

from __future__ import annotations

import random
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_helper import cjk, lineage
from local_helper.lineage import Gap, affected, earlier, pieces, trace
from local_helper.projections import describe, errand, screen, summary, vectors, voice
from local_helper.projections.screen_video import VIDEO
from local_helper.secretary import AUDIT_TYPED, CHECKLIST, FACT, HABIT, MESSAGE, PROACTIVE, REMINDER, SOURCE as SECRETARY, consent

SCREEN, PHONE, MAIL = "mac:screen", "iphone:voice", "mail:me@example.com"
T = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
UTC = timezone.utc
NOT_SCOPED = (lineage._BUILT, lineage._BEHIND, lineage._SAID, lineage._OPEN_TIMES, lineage._UNREAD, summary._APPS, summary._DESCRIBED_FROM, summary._SUMMED_FROM)


def at(minutes: float) -> datetime:
    return T + timedelta(minutes=minutes)


WRITTEN = at(500)                    # when every description and summary here was stored


def stored(inputs: dict | None, written: datetime = WRITTEN) -> dict | None:
    """What the statements that store a text make of its inputs: they add the time of the row."""
    return None if inputs is None else {"at": written.isoformat(), **inputs}


class Rows(list):
    def fetchall(self) -> list:
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class Ledger:
    """visible: the sources this caller may see, None is all of them."""

    def __init__(self) -> None:
        self.records, self.visible = {}, None
        self.segments, self.descriptions, self.summaries, self.transcripts = [], [], [], []
        self.rows, self.turns, self.projections, self.behind, self.apps = [], [], [], [], []
        self.given, self.unread = {}, set()

    def add(self, seq: int, source: str, kind: str, ext_id: str, t: datetime, *, end=None, payload=None, files=(), erased=False) -> int:
        assert seq not in self.records
        self.records[seq] = {"seq": seq, "source_id": source, "kind": kind, "ext_id": ext_id, "content_sha256": f"content-{seq}", "t_event": t,
                             "t_end": end or t, "payload": payload or {}, "files": list(files), "erased": erased, "gone": False}
        return seq

    def sees(self, r: dict) -> bool:
        return self.visible is None or r["source_id"] in self.visible

    @contextmanager
    def cursor(self):
        yield self

    def _named(self, r: dict) -> tuple:
        return r["source_id"], r["kind"], r["ext_id"]

    def execute(self, sql: str, args=()) -> Rows:
        assert sql.count("%s") == len(args) and sql.count("%") == len(args), sql
        got = [r for r in self._answer(sql, args)]
        return Rows(got if sql in NOT_SCOPED else [r for r in got if self.sees(r)])

    def _answer(self, sql: str, args) -> list[dict]:
        records = self.records.values()
        if sql == lineage._RECORDS:
            return [{**r, "superseded": any(self._named(n) == self._named(r) and n["seq"] > r["seq"] for n in records)} for r in records if r["seq"] in args[0]]
        if sql == lineage._CHANGED:
            return [r for r in records if r["seq"] in args[0]]
        if sql == lineage._VERSIONS:
            return [r for r in records if self._named(r) in set(zip(*args))]
        if sql == lineage._EARLIER:
            return [{**o} for o in records if any(self._named(o) == self._named(self.records[n]) and o["seq"] < n for n in args[0])]
        if sql == lineage._OWN:
            last = {self._named(r): r for r in sorted(records, key=lambda r: r["seq"]) if self._named(r) in set(zip(*args))}
            return [r for r in last.values() if not r["gone"]]
        if sql == lineage._OWN_AT:
            return [r for r in records if r["seq"] in args[0] and not r["erased"]]
        if sql == lineage._SOURCES:
            return [{"source_id": s} for s in {r["source_id"] for r in records} & set(args[0])]
        if sql == lineage._OPEN_TIMES:
            return [{"a": a, "b": b} for a, b in zip(*args) if all(self.sees(r) for r in records if r["kind"] in (screen.FRAME, voice.MEMO) and a <= r["t_event"] < b)]
        if sql == lineage._UNREAD:
            return [dict(zip(("name", "source_id", "bucket"), x)) for x in zip(*args[:3]) if x in self.unread]
        if sql == summary._DESCRIBED_FROM:
            return [{"source_id": s, "name": x, **self.given[s, x]} for s, x in zip(*args)]
        if sql == summary._SUMMED_FROM:
            return [{**r, "name": r["t_start"], "named": [r["seq"]]} for r in self.summaries if r["level"] == "hour" and r["day"] == args[0]]
        if sql == lineage._REMEMBERED_AFTER:
            return [r for r in records if r["source_id"] == args[0] and r["kind"] in args[1] and r["seq"] > args[2]]
        if sql == lineage._SAID:
            return [t for t in self.turns if (t["conversation_id"], t["turn"]) in set(zip(*args))]
        if sql in (lineage._BUILT, lineage._BEHIND):
            return self.projections if sql == lineage._BUILT else self.behind
        if sql in (lineage._ROWS_OF, lineage._PIECES):
            return [r for r in self.rows if self._named(r) in set(zip(*args[:3]))]
        if sql == lineage._ROWS_FROM:
            return [r for r in self.rows if r["record_seq"] in args[0]]
        if sql == lineage._SUMMARIES:
            return [r for r in self.summaries if (r["source_id"], r["level"], r["t_start"]) in set(zip(*args))]
        if sql == lineage._SUMMARIES_FROM:           # like the other candidates: every row there is
            return self.summaries
        for own, candidates, rows in ((lineage._SEGMENTS, lineage._SEGMENTS_FROM, self.segments), (lineage._DESCRIPTIONS, lineage._DESCRIPTIONS_FROM, self.descriptions),
                                      (lineage._TRANSCRIPTS, lineage._TRANSCRIPTS_FROM, self.transcripts)):
            if sql == own:
                return [r for r in rows if (r["source_id"], r["ext_id"]) in set(zip(*args))]
            if sql == candidates:
                return rows
        if sql == summary._APPS:
            return self.apps
        if len(args) == 3 and args[0] == errand.SOURCE:                      # errand.docs, the projectors' own
            return [{**r, "tz_offset_min": 0} for r in records if r["source_id"] == args[0] and r["kind"] in args[1] and errand.id_of(r["ext_id"]) in args[2] and not r["erased"]]
        raise AssertionError(f"not a query of this module: {sql}")

    # ── outputs ──

    def segment(self, ext_id: str, frames: list[int]) -> tuple:
        self.segments.append({"source_id": SCREEN, "ext_id": ext_id, "frame_seqs": frames})
        return SCREEN, screen.SEGMENT, ext_id

    def describe(self, ext_id: str, frames: list[int], inputs: dict | None, images=()) -> tuple:
        r = {n: self.records[n] for n in frames}
        self.descriptions.append({"source_id": SCREEN, "ext_id": ext_id, "frame_seqs": frames, "image_seqs": list(images), "inputs": stored(inputs), "prompt": "p", "model": "m",
                                  "image_width": 1920, "described_at": WRITTEN, "t_start": r[frames[0]]["t_event"], "t_end": r[frames[-1]]["t_event"]})
        return SCREEN, describe.DESCRIPTION, ext_id

    def summarize(self, period, **changed) -> tuple:
        """Stores what worker._summarize stores for this hour or day."""
        self.given.update({(s["source_id"], s["ext_id"]): {"inputs": stored(s["given"]), "named": s["frame_seqs"], "shown": s["shown"]} for s in getattr(period, "segs", ())})
        _, row = summary.request(self, period, "m")
        self.summaries.append({**row, "a": row["t_start"], "b": row["t_end"], "summary": "…", "blocks": [], "inputs": stored(row["inputs"]), "summarized_at": WRITTEN, **changed})
        return row["source_id"], {"hour": summary.HOUR, "day": summary.DAY}[row["level"]], summary.ext_id(row["t_start"])

    def remember(self, seq: int, kind: str, ext_id: str, seen: dict | None, **payload) -> tuple:
        self.add(seq, SECRETARY, kind, ext_id, at(200), payload={**payload, **({} if seen is None else {"seen": seen})})
        return SECRETARY, kind, ext_id

    def index(self, doc: tuple, seq: int, tab: str = "search_docs", part: int = 0, text: str | None = "x", made_by: str | None = None) -> None:
        self.rows.append({"tab": tab, "source_id": doc[0], "kind": doc[1], "ext_id": doc[2], "part": part, "record_seq": seq, "t_event": T, "text": text,
                          "text_sha256": sha256(text.encode()).hexdigest() if tab == "chunks" else None, "made_by": made_by})


def seg(frames: list[int], start: float, given: dict | None, what: str | None = "写代码") -> dict:
    """given, shown: the columns inputs and image_seqs of its description."""
    return {"source_id": SCREEN, "ext_id": f"f{frames[0]}", "t_start": at(start), "t_end": at(start + 1), "app": "Editor", "window_name": "main.py",
            "frame_seqs": frames, "what": what, "details": [], "described": True, "described_at": WRITTEN, "given": given,
            "shown": [i["seq"] for i in (given or {}).get("images", [])]}


def said(seq: int, minute: float, text: str = "周五交报告") -> dict:
    return {"record_seq": seq, "source_id": PHONE, "t_event": at(minute), "t_start": at(minute), "audio_sha256": "audio", "audio_s": 30.0, "text": text, "names": None}


def day_of(ledger: Ledger, source: str = SCREEN) -> summary.Day:
    return summary.Day(source, date(2026, 12, 8), [dict(r) for r in ledger.summaries if r["level"] == "hour"])


def hour(segs: list[dict], memos: list[dict] = (), start: datetime = T) -> summary.Hour:
    return summary.Hour(SCREEN if segs else PHONE, start, UTC, segs, list(memos))


@pytest.fixture()
def ledger() -> Ledger:
    """Two frames and their MP4 file, two versions of a memo from the phone, one more frame in another hour, one mail."""
    x = Ledger()
    x.add(1, SCREEN, screen.FRAME, "f1", at(5))
    x.add(2, SCREEN, screen.FRAME, "f2", at(5.5))
    x.add(3, SCREEN, VIDEO, "v1", at(5), end=at(5.5), files=["mp4-1"])
    x.add(4, PHONE, voice.MEMO, "m1", at(20), files=["audio-old"])
    x.add(5, PHONE, voice.MEMO, "m1", at(20), files=["audio"])
    x.add(6, SCREEN, screen.FRAME, "f6", at(65))
    x.add(7, MAIL, "mail.message", "<a@example.com>", at(30), files=["pdf"])
    return x


GIVEN = describe.inputs([1, 2, 3], images=[{"seq": 1, "sha256": "mp4-1", "frame": 0, "video": 3}])
# What an hour written from that description and the newer memo records
WHOLE = {**describe.inputs([1, 2, 3, 5], files=[(3, "mp4-1"), (5, "audio")]), "memo_prompt": [summary.MEMO_VERSION, [5]]}
WITHOUT_MEMO = describe.inputs([1, 2, 3], files=[(3, "mp4-1")])      # holds together, as long as nothing says that there was a memo


# ───────────── A summary from two sources ─────────────

def test_an_hour_from_the_screen_and_the_phone_names_every_version(ledger):
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    x = trace(ledger, [doc])[doc]
    assert x.complete and [i.seq for i in x.inputs] == [1, 2, 3, 5] and ledger.summaries[0]["inputs"] == stored(WHOLE)
    assert doc[0] == SCREEN and x.sources == {SCREEN, PHONE}          # the row carries one source, the lineage both
    memo = x.inputs[-1]
    assert (memo.source, memo.kind, memo.ext_id, memo.content, memo.files, memo.superseded) == (PHONE, voice.MEMO, "m1", "content-5", ("audio",), False)
    assert x.process == {"prompt": summary.PROMPT_VERSION, "model": "m", "memo_prompt": summary.MEMO_VERSION}
    assert x.within({SCREEN, PHONE}) and not x.within({SCREEN}) and not x.within({PHONE})


def test_a_changed_memo_reaches_its_hour_and_day_and_nothing_else(ledger):
    first = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    other = ledger.summarize(hour([seg([6], 65, describe.inputs([6]))], start=at(60)))
    ledger.apps = [{"app": "Editor", "minutes": 1.0, "seqs": [1, 2, 6]}]
    day = ledger.summarize(day_of(ledger))
    segment, untouched = ledger.segment("f1", [1, 2]), ledger.segment("f6", [6])
    ledger.add(8, PHONE, voice.MEMO, "m1", at(20))                    # the phone sent the memo again
    assert earlier(ledger, [8]) == [4, 5]

    got = affected(ledger, earlier(ledger, [8]))
    assert got.made_from == tuple(sorted([first, day])) and got.settled
    assert trace(ledger, [first])[first].inputs[-1].superseded        # and the hour itself says that its input is an old version
    assert affected(ledger, [8]) == lineage.Affected()                # nothing was made from the new version yet
    assert affected(ledger, [4]).made_from == ()                      # nor from the one before the one that was used
    assert affected(ledger, [6]).made_from == tuple(sorted([other, day, untouched]))
    assert affected(ledger, [2]).made_from == tuple(sorted([first, day, segment]))
    assert affected(ledger, [7]) == lineage.Affected()                # a mail from the same hour is no input


def test_a_day_adds_the_frames_its_minutes_were_counted_from(ledger):
    ledger.summarize(hour([], [said(5, 20)]))
    ledger.apps = [{"app": "Editor", "minutes": 1.0, "seqs": [6]}]
    day = ledger.summarize(day_of(ledger, PHONE))
    x = trace(ledger, [day])[day]
    assert x.complete and [(i.seq, i.spans) for i in x.inputs] == [(5, None), (6, ())] and x.sources == {SCREEN, PHONE}      # of a counted frame no text was used


def test_a_long_memo_and_a_full_prompt_say_which_part_was_given(ledger):
    long = "字" * (summary.MEMO_CHARS + 10)
    period = hour([seg([1], 5, describe.inputs([1])), {**seg([2], 7, describe.inputs([2])), "t_end": at(9)}], [said(5, 20, long)])
    doc = ledger.summarize(period)
    ledger.summaries[-1]["inputs"]["left_out"] = period.left_out(1)   # as worker._summarize does when the prompt lists the longest segment only
    x = trace(ledger, [doc])[doc]
    half = summary.MEMO_CHARS // 2
    assert x.inputs[-1].spans == ((0, half), (half + 10, len(long))) and "".join(long[a:b] for a, b in x.inputs[-1].spans) == "字" * summary.MEMO_CHARS
    assert [i.spans for i in x.inputs[:-1]] == [None, None] and x.left_out == (1,)
    assert x.uses([1])                                                # left out of the prompt, but the prompt says how many were


# ───────────── Incomplete lineage ─────────────

# One field each that is not what describe.Stored says. The first four failed the whole call before.
SHAPES = {"files": [None], "cut": [[5]], "images": [{}], "gaps": ["unknown"], "seqs": [1, 2, 3, "5"], "left_out": None, "memo_prompt": summary.MEMO_VERSION, "a later field": 1}
UNUSABLE = {
    **{f"{k} has another shape": stored({**WHOLE, k: v}) for k, v in SHAPES.items()},
    "the memo is only named next to its prompt": stored({**WITHOUT_MEMO, "memo_prompt": WHOLE["memo_prompt"]}),
    "a prompt for memos and no memo": stored({**WITHOUT_MEMO, "memo_prompt": [summary.MEMO_VERSION, []]}),
    "before 037": None,
    "written again by the program before 037": stored(WHOLE, at(499)),
    "the memo is missing": stored({**WHOLE, "seqs": [1, 2, 3]}),                         # files still names it
    "the video record is missing": stored({**WHOLE, "seqs": [1, 2, 5]}),
    "the frame its row names is missing": stored({**WHOLE, "seqs": [2, 3, 5]}),
    "no record at all": stored({**WHOLE, "seqs": []}),
    "a frame without text is missing": stored({**WHOLE, "cut": [[9, []]]}),
    "a frame left out of the prompt is missing": stored({**WHOLE, "left_out": [9]}),
    "a field is missing": stored({k: v for k, v in WHOLE.items() if k != "gaps"}),
    "only the time": stored({}),
    "empty": {},
    "no time": WHOLE,
    "a time that is none": {**WHOLE, "at": "then"},
}


@pytest.mark.parametrize("inputs", UNUSABLE.values(), ids=UNUSABLE)
def test_a_summary_without_usable_inputs_is_unknown_and_not_one_input(ledger, inputs):
    """The hour records WHOLE (test_an_hour_from_the_screen_and_the_phone_names_every_version). What is left of a damaged record is not a shorter answer."""
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]), inputs=inputs)
    ledger.index(doc, 1)                                              # its search row names one record, the first frame
    x = trace(ledger, [doc])[doc]
    assert not x.complete and x.inputs == () and {g.why for g in x.gaps} == {lineage.NOT_RECORDED}
    assert not x.within({SCREEN}) and not x.within({SCREEN, PHONE, MAIL, SECRETARY})        # a gap allows nothing, whatever is allowed

    memo = affected(ledger, [5])
    assert memo.made_from == () and list(memo.unresolved) == [doc] and not memo.settled     # not claimed, not dropped
    assert affected(ledger, [1]).made_from == (doc,)                  # the search row does name this one
    assert affected(ledger, [7]) == lineage.Affected()                # a mail can never be what is missing
    ledger.add(9, SCREEN, screen.FRAME, "f9", at(180))
    assert affected(ledger, [9]) == lineage.Affected()                # nor a frame hours later

    day = ledger.summarize(day_of(ledger))                            # a day written from this hour does not know more than the hour does
    assert trace(ledger, [day])[day].inputs == () and set(affected(ledger, [5]).unresolved) == {doc, day}


@pytest.mark.parametrize("field", SHAPES)
def test_a_row_that_cannot_be_read_leaves_the_others_as_they_were(ledger, field):
    """In one call with documents that are intact. Only the damaged one becomes unknown, and with the row put back it is known again."""
    described = ledger.describe("f1", [1, 2], GIVEN, images=[1])
    first = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    other = ledger.summarize(hour([seg([6], 65, describe.inputs([6]))], start=at(60)))
    docs = [described, first, other]
    whole = trace(ledger, docs)
    assert all(x.complete for x in whole.values()) and set(affected(ledger, [3]).made_from) == {described, first}
    for row, doc, intact in ((ledger.descriptions[0], described, first), (ledger.summaries[0], first, described)):
        kept, row["inputs"] = row["inputs"], {**row["inputs"], field: SHAPES[field]}
        got, hit = trace(ledger, docs), affected(ledger, [3])
        assert {g.why for g in got[doc].gaps} == {lineage.NOT_RECORDED} and not got[doc].within({SCREEN, PHONE})
        assert all(got[d] == whole[d] for d in docs if d != doc) and hit.made_from == (intact,) and list(hit.unresolved) == [doc]
        row["inputs"] = kept
    assert trace(ledger, docs) == whole


def test_an_hour_without_a_memo_is_whole_without_one(ledger):
    """The control for the two cases above that take the memo out: the writer records just that for an hour without a memo, and it is good evidence."""
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)]))
    x = trace(ledger, [doc])[doc]
    assert ledger.summaries[0]["inputs"] == stored(WITHOUT_MEMO) and "memo_prompt" not in x.process
    assert x.within({SCREEN}) and [i.seq for i in x.inputs] == [1, 2, 3]
    assert affected(ledger, [5]) == lineage.Affected() and affected(ledger, [3]).made_from == (doc,)


def test_a_day_that_was_given_no_text_of_a_record_has_no_inputs_and_no_gap(ledger):
    """Its only hour failed, and no frames were counted. Here an empty record is the whole answer, and has to stay one."""
    ledger.summarize(hour([], [said(5, 20)]), summary=None)
    day = ledger.summarize(day_of(ledger, PHONE))
    x = trace(ledger, [day])[day]
    assert ledger.summaries[-1]["inputs"] == stored(describe.inputs([])) and x.complete and x.inputs == ()


def test_one_unknown_part_leaves_the_whole_unknown(ledger):
    """A description from before 037 does not say which file its screenshots came from, nor which earlier frames it left text out for. The hour and the day
    written from it say so too."""
    first = ledger.summarize(hour([seg([1, 2], 5, None)], [said(5, 20)]))
    second = ledger.summarize(hour([seg([6], 65, describe.inputs([6]))], start=at(60)), inputs=None)
    day = ledger.summarize(day_of(ledger))
    got = trace(ledger, [first, second, day])
    assert [(i.seq, i.spans) for i in got[first].inputs] == [(1, None), (2, None), (5, None)]         # it does not say that a frame's text was not used either
    assert [(g.why, g.kinds) for g in got[first].gaps] == [(lineage.NOT_RECORDED, (VIDEO,)), (lineage.NOT_RECORDED, (screen.FRAME,))]
    assert not got[day].complete and [i.seq for i in got[day].inputs] == [1, 2, 5]
    assert not any(x.within({SCREEN, PHONE}) for x in got.values())
    assert set(affected(ledger, [3]).unresolved) == {first, day}      # the second hour is unknown too, but the file is not from its time
    assert set(affected(ledger, [6]).unresolved) == {second, day}     # this one can be what the second hour, and so the day, does not say


def test_a_failed_description_leaves_no_gap(ledger):
    doc = ledger.summarize(hour([seg([1, 2], 5, None, what=None)]))   # no text of a model went in: the frames are all there is, and only their time and window
    x = trace(ledger, [doc])[doc]
    assert x.complete and [i.spans for i in x.inputs] == [(), ()]


def test_the_older_program_cannot_leave_its_text_with_the_inputs_of_another(ledger):
    """It writes a text again, changes the time of the row, and leaves the column it does not know. The hour and day written from that row do not trust it either."""
    described = ledger.describe("f1", [1, 2], GIVEN, images=[1])
    first = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    day = ledger.summarize(day_of(ledger))
    assert all(x.complete for x in trace(ledger, [described, first, day]).values())
    ledger.descriptions[0]["described_at"] = ledger.summaries[0]["summarized_at"] = at(600)
    got = trace(ledger, [described, first])
    assert [i.seq for i in got[described].inputs] == [1, 2] and got[first].inputs == () and not any(x.within({SCREEN, PHONE}) for x in got.values())
    assert set(affected(ledger, [3]).unresolved) == {described, first} and affected(ledger, [3]).made_from == (day,)
    again = ledger.summarize(day_of(ledger))
    assert not trace(ledger, [again])[again].complete


def test_a_document_that_does_not_exist_is_not_an_empty_lineage(ledger):
    docs = [(SCREEN, summary.HOUR, "not a time"), (SCREEN, summary.HOUR, summary.ext_id(T)), (SCREEN, screen.SEGMENT, "none"), (MAIL, "mail.message", "none"), (SECRETARY, FACT, "none")]
    got = trace(ledger, docs)
    assert set(got) == set(docs) and all(not x.complete and not x.within({x.doc[0]}) for x in got.values())
    assert trace(ledger, []) == {} and pieces(ledger, docs) == [] and affected(ledger, []) == lineage.Affected()


# ───────────── Scope ─────────────

def test_an_input_out_of_sight_is_a_gap_without_a_name(ledger):
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    ledger.visible = {SCREEN}
    x = trace(ledger, [doc])[doc]
    assert [i.seq for i in x.inputs] == [1, 2, 3] and x.gaps == (Gap(lineage.HIDDEN, known=True),)
    assert not x.within({SCREEN}) and PHONE not in repr(x) and "seq=5" not in repr(x) and "memo" not in repr(x)
    assert affected(ledger, [5]) == affected(ledger, [999]) == lineage.Affected()           # a hidden record answers like one that does not exist
    assert affected(ledger, [5, 1]) == affected(ledger, [1]) and affected(ledger, [1]).made_from == (doc,)
    ledger.visible = {PHONE}                                          # the summary itself is out of sight
    assert affected(ledger, [5]) == lineage.Affected() and not trace(ledger, [doc])[doc].complete


def test_an_erased_input_is_known_and_still_not_complete(ledger):
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    ledger.records[5]["erased"] = True
    x = trace(ledger, [doc])[doc]
    assert [i.seq for i in x.inputs] == [1, 2, 3, 5] and [g.why for g in x.gaps] == [lineage.ERASED] and not x.within({SCREEN, PHONE})
    assert affected(ledger, [5]).made_from == (doc,) and affected(ledger, [4]) == lineage.Affected()


# ───────────── Descriptions, transcripts ─────────────

def test_a_description_names_the_file_its_screenshot_came_from(ledger, monkeypatch):
    """What describe.build records, with a stand-in for the video and the model."""
    monkeypatch.setattr(describe.video, "read", lambda conn, blobs, sha: b"")
    monkeypatch.setattr(describe.video, "frame_jpeg", lambda data, index, width: b"")
    frames = [{"seq": 1, "t_event": at(5), "payload": {"text": "甲" * 50}, "blob": None, "mp4": "mp4-1", "offset_index": 4, "video_seq": 3},
              {"seq": 2, "t_event": at(5.5), "payload": {"text": "乙" * 900}, "blob": None, "mp4": None, "offset_index": None, "video_seq": None}]
    conn = SimpleNamespace(execute=lambda sql, args: Rows(frames if sql == describe._FRAMES else []))
    room = SimpleNamespace(room=lambda *a: describe.IMAGE_TOKENS + 1500, tokens=len)
    job = describe.build(conn, SimpleNamespace(vision=room, blobs=None), {**seg([1, 2], 5, None), "url": None})
    assert job.inputs["seqs"] == [1, 2, 3] and job.inputs["images"] == [{"seq": 1, "sha256": "mp4-1", "frame": 4, "video": 3}] and job.inputs["gaps"] == []
    [[seq, [[start, end]]]] = job.inputs["cut"]                       # the short frame is whole, the long one is not
    assert seq == 2 and start == 0 and 50 <= end < 900 and "乙" * end in job.content[-1]["text"] and "乙" * (end + 1) not in job.content[-1]["text"]

    doc = ledger.describe("f1", [1, 2], job.inputs, images=[1])
    x = trace(ledger, [doc])[doc]
    assert x.complete and [i.seq for i in x.inputs] == [1, 2, 3] and x.images[0]["sha256"] == "mp4-1" and x.inputs[1].spans == ((0, end),)
    assert affected(ledger, [3]).made_from == (doc,)                  # the MP4 file came in a new version


@pytest.mark.parametrize("inputs", [None, describe.inputs([1, 3], images=GIVEN["images"]), describe.inputs([1, 2]), stored(GIVEN, at(499)),
                                    {**GIVEN, "seqs": [1, 2]}, {**GIVEN, "files": []}, {**GIVEN, "cut": [[90, []]]}, {},
                                    {**GIVEN, "files": [None]}, {**GIVEN, "cut": [[1]]}, {**GIVEN, "gaps": [summary.DESCRIBED]}],
                         ids=["before 037", "a frame short", "other pictures", "written again by the program before 037",
                              "the video record is missing", "a picture without its file", "an earlier frame is missing", "only the time",
                              "a file that is none", "a cut without its place", "it says itself that it is not whole"])
def test_a_description_whose_record_does_not_fit_keeps_the_frames_of_its_row(ledger, inputs):
    doc = ledger.describe("f1", [1, 2], inputs, images=[1])
    x = trace(ledger, [doc])[doc]
    assert [i.seq for i in x.inputs] == [1, 2] and {g.why for g in x.gaps} == {lineage.NOT_RECORDED} and not x.within({SCREEN})
    assert list(affected(ledger, [3]).unresolved) == [doc]
    ledger.add(9, SCREEN, VIDEO, "v9", at(40), end=at(41))
    ledger.add(10, "other:screen", VIDEO, "v1", at(5), end=at(6))
    assert affected(ledger, [9, 10]) == lineage.Affected()            # another time, another source: ruled out

    first = ledger.summarize(hour([{**seg([1, 2], 5, inputs), "shown": [1]}]))           # an hour written from it judges it the same way
    x = trace(ledger, [first])[first]
    assert [i.seq for i in x.inputs] == [1, 2] and {g.why for g in x.gaps} == {lineage.NOT_RECORDED} and not x.within({SCREEN})
    assert set(affected(ledger, [3]).unresolved) == {doc, first}


def test_a_description_from_text_alone_needs_no_file(ledger):
    doc, old = ledger.describe("f1", [1, 2], describe.inputs([1, 2])), ledger.describe("f6", [6], None)
    assert trace(ledger, [doc])[doc].complete
    ledger.add(9, SCREEN, screen.FRAME, "f9", at(40))
    ledger.add(10, SCREEN, screen.FRAME, "f10", at(3))
    assert [g.kinds for g in trace(ledger, [old])[old].gaps] == [(screen.FRAME,)] and list(affected(ledger, [9]).unresolved) == [old]
    assert affected(ledger, [3]) == affected(ledger, [10]) == lineage.Affected()             # no file, and more than an hour before it


@pytest.mark.parametrize("lost", ["mp4-1", "audio"])
def test_a_file_that_is_gone_from_its_record_leaves_everything_read_from_it_incomplete(ledger, lost):
    """Only the reference in the ledger counts. A file of the same time on another record is no substitute."""
    described = ledger.describe("f1", [1, 2], GIVEN, images=[1])
    ledger.transcripts.append({"source_id": PHONE, "ext_id": "m1", "record_seq": 5, "audio_sha256": "audio", "model": "asr", "names_dict": "d"})
    transcript = PHONE, voice.TRANSCRIPT, "m1"
    first = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    alone = ledger.summarize(hour([seg([6], 65, describe.inputs([6]))], start=at(60)))
    day = ledger.summarize(day_of(ledger))
    docs = [described, transcript, first, alone, day]
    assert all(x.complete for x in trace(ledger, docs).values())
    owner = 3 if lost == "mp4-1" else 5
    ledger.records[owner]["files"] = []
    ledger.add(9, SCREEN if owner == 3 else PHONE, VIDEO if owner == 3 else voice.MEMO, "near", ledger.records[owner]["t_event"], files=[lost])
    got = trace(ledger, docs)
    want = {first, day, described if owner == 3 else transcript}
    assert {d for d, x in got.items() if not x.complete} == want and all(got[d].gaps == (Gap(lineage.FILE, known=True),) and not got[d].within({SCREEN, PHONE}) for d in want)
    assert set(affected(ledger, [owner]).made_from) == want and affected(ledger, [9]) == lineage.Affected()           # which record it was is still known
    ledger.records[owner]["files"] = ["another"]
    assert not trace(ledger, [first])[first].complete


def test_a_screenshot_kept_with_its_frame_is_looked_for_there(ledger):
    given = describe.inputs([1, 2], images=[{"seq": 1, "sha256": "jpeg", "frame": 0, "video": None}])
    doc = ledger.describe("f1", [1, 2], given, images=[1])
    assert given["files"] == [[1, "jpeg"]] and [g.why for g in trace(ledger, [doc])[doc].gaps] == [lineage.FILE]
    ledger.records[1]["files"] = ["jpeg"]
    assert trace(ledger, [doc])[doc].complete


# ───────────── Which characters ─────────────

def built(texts: list[str], room: int, before: list[tuple[int, str]] = ()) -> describe.Job:
    """describe.build for frames 1, 2, … that show these texts. before: earlier frames of the same window."""
    frames = [{"seq": i, "t_event": at(5 + i / 10), "payload": {"text": x}, "blob": None, "mp4": None, "offset_index": None, "video_seq": None} for i, x in enumerate(texts, 1)]
    conn = SimpleNamespace(execute=lambda sql, args: Rows(frames if sql == describe._FRAMES else [{"seq": n, "text": x} for n, x in before]))
    vision = SimpleNamespace(room=lambda *a: room, tokens=len)
    return describe.build(conn, SimpleNamespace(vision=vision, blobs=None), {**seg(list(range(1, len(texts) + 1)), 5, None), "url": None})


def used(job: describe.Job, seq: int, text: str) -> str:
    """The text the spans of this frame point at."""
    cut = dict(job.inputs["cut"])
    return "\n".join(text[a:b] for a, b in cut[seq]) if seq in cut else text


@pytest.mark.parametrize("earlier_segment", [False, True])
def test_spans_point_into_the_text_of_the_frame_and_not_into_what_was_left_of_it(earlier_segment):
    """The frame repeats a line shown before. That line is left out before the text is cut, so what was given does not start at 0."""
    old, text = "甲" * 50, "甲" * 50 + "\n" + "乙" * 900
    seq, job = (1, built([text], 1500, [(90, old)])) if earlier_segment else (2, built([old, text], 1500))
    prompt = job.content[-1]["text"]
    [[start, end]] = dict(job.inputs["cut"])[seq]
    assert start == 51 and 51 < end < 951 and used(job, seq, text) == "乙" * prompt.count("乙") and (("甲" in prompt) is not earlier_segment)


def test_spans_give_back_exactly_the_text_that_was_sent():
    """Indents, blank lines, other line breaks, repeats and cuts, over synthetic screens."""
    rng = random.Random(33)
    for _ in range(300):
        texts = ["".join(rng.choice(["  ", "\t", ""]) + rng.choice("甲乙丙丁戊己庚辛") * rng.randrange(0, 60) + rng.choice(["\n", "\n\n", "\r\n", "\u2028", " \n"])
                         for _ in range(rng.randrange(0, 8))) for _ in range(rng.randrange(1, 5))]
        job = built(texts, rng.choice([700, 900, 100_000]) + 1000, [(90, texts[-1][:40])])
        sent = [x for i, text in enumerate(texts, 1) if (x := used(job, i, text))]
        assert all(x in job.content[-1]["text"] for x in sent)
        if "放不下" not in job.content[-1]["text"]:                      # nothing cut: the frames' parts, one after the other, are the whole material
            assert "\n".join(sent) in job.content[-1]["text"].replace("（没有新出现的字）", "") or not sent
        assert all(0 <= a < b <= len(texts[n - 1]) for n, spans in job.inputs["cut"] if n != 90 for a, b in spans)


def test_a_frame_that_text_was_left_out_for_is_an_input_without_text(ledger):
    """Its text was not sent. If it changes, what is left out changes: a lookup from it has to find the description."""
    ledger.add(90, SCREEN, screen.FRAME, "f90", at(2))
    ledger.add(91, SCREEN, screen.FRAME, "f91", at(3))
    ledger.add(92, SCREEN, screen.FRAME, "f92", at(4))
    job = built(["甲" * 9 + "\n" + "乙" * 9, "乙" * 9], 100_000, [(90, "甲" * 9), (91, "甲" * 9 + "\n" + "丙"), (92, "丁")])
    assert job.inputs["seqs"] == [1, 2, 90] and dict(job.inputs["cut"]) == {1: [[10, 19]], 2: [], 90: []}
    doc = ledger.describe("f1", [1, 2], job.inputs)
    x = trace(ledger, [doc])[doc]
    assert x.complete and [(i.seq, i.spans) for i in x.inputs] == [(1, ((10, 19),)), (2, ()), (90, ())] and x.within({SCREEN})
    assert affected(ledger, [90]).made_from == affected(ledger, [2]).made_from == (doc,)
    assert affected(ledger, [91]) == affected(ledger, [92]) == lineage.Affected()            # frame 90 showed that line already, frame 92 none of it
    first = ledger.summarize(hour([seg([1, 2], 5, job.inputs)]))
    assert [(i.seq, i.spans) for i in trace(ledger, [first])[first].inputs] == [(1, ((10, 19),)), (2, ()), (90, ())]


def test_a_transcript_comes_from_one_version_and_its_recording(ledger):
    ledger.transcripts.append({"source_id": PHONE, "ext_id": "m1", "record_seq": 5, "audio_sha256": "audio", "model": "asr", "names_dict": "d"})
    doc = PHONE, voice.TRANSCRIPT, "m1"
    x = trace(ledger, [doc])[doc]
    assert x.complete and [(i.seq, i.files) for i in x.inputs] == [(5, ("audio",))] and x.process == {"model": "asr", "names": "d"}
    assert affected(ledger, [4]) == lineage.Affected() and affected(ledger, [5]).made_from == (doc,)


# ───────────── Fragments, vectors, events ─────────────

def test_pieces_say_which_characters_they_hold(ledger):
    doc = MAIL, "mail.message", "<a@example.com>"
    text = "".join(chr(0x4E00 + i % 5000) for i in range(9000))
    for i, x in enumerate(cjk.segments(text)):
        ledger.index(doc, 7, part=i, text=x)
    for i, x in enumerate(vectors.split_chunks(text, 800, 100)):
        ledger.index(doc, 7, "chunks", i, x, "space-1")
    ledger.index(doc, 7, "events", 31, None, "jsonld@2")
    ledger.projections = [{"name": "vectors", "version": 9, "fingerprint": "space-1|chunks=800/100/v2|screen=v1"}]
    got = pieces(ledger, [doc])
    assert [p.table for p in got].count("search_docs") == 3 and all(p.lineage.complete and [i.seq for i in p.lineage.inputs] == [7] for p in got)
    for p, r in zip(got, ledger.rows):
        assert r["text"] is None or text[slice(*p.span)] == r["text"]
    vector, event = got[3], got[-1]
    assert vector.text_sha256 == sha256(text[:800].encode()).hexdigest() and vector.made_by == "space-1" and vector.lineage.inputs[0].files == ("pdf",)
    assert (event.table, event.part, event.span, event.made_by) == ("events", 31, None, "jsonld@2")
    assert affected(ledger, [7]).made_from == (doc,)

    ledger.projections[0]["fingerprint"] = "space-1"                  # the size of the pieces is not known: the source is, the characters are not
    assert [p.span for p in pieces(ledger, [doc]) if p.table == "chunks"] == [None] * vectors.split_chunks(text, 800, 100).__len__()


def test_a_row_that_was_not_written_again_yet_names_its_own_version(ledger):
    doc = PHONE, voice.MEMO, "m1"
    ledger.index(doc, 4)
    ledger.index(doc, 5, "chunks", text="y")
    ledger.behind = [{"name": "search"}]
    assert [[i.seq for i in p.lineage.inputs] for p in pieces(ledger, [doc])] == [[4], [5]]
    got = affected(ledger, [4])
    assert got.made_from == (doc,) and got.behind == ("search",) and not got.settled


def test_a_piece_of_an_hour_comes_from_all_of_it_or_says_it_is_old(ledger, monkeypatch):
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    ledger.index(doc, 1, text="2026-12-08\n写代码")
    ledger.index(doc, 1, "chunks", text="2026-12-08\n别的")
    ledger.projections = [{"name": "vectors", "version": 9, "fingerprint": "s|chunks=800/100/v2"}]
    monkeypatch.setattr(lineage, "_texts", lambda conn, rows: {(t, doc): (1, "2026-12-08\n写代码", None) for t in ("search_docs", "chunks")})
    fresh, old = pieces(ledger, [doc])
    assert fresh.lineage.complete and fresh.span == (0, 14) and fresh.lineage.sources == {SCREEN, PHONE}
    assert [g.why for g in old.lineage.gaps] == [lineage.STALE] and old.span is None and not old.lineage.within({SCREEN, PHONE})
    assert [i.seq for i in old.lineage.inputs] == [1] and old.lineage.process == {}          # the record the row names, not the sources of the new text


def test_the_same_text_in_an_index_that_is_behind_is_not_the_same_source(ledger, monkeypatch):
    """The hour was written again from a new version of the memo, word for word the same. The index has not read that yet: its row is from the old one."""
    doc = ledger.summarize(hour([seg([1, 2], 5, GIVEN)], [said(5, 20)]))
    ledger.index(doc, 1, text="写代码")
    ledger.index(doc, 1, "chunks", text="写代码")
    ledger.projections = [{"name": "vectors", "version": 9, "fingerprint": "s|chunks=800/100/v2"}]
    monkeypatch.setattr(lineage, "_texts", lambda conn, rows: {(t, doc): (1, "写代码", None) for t in ("search_docs", "chunks")})
    ledger.unread = {("search", SCREEN, T), ("vectors", SCREEN, at(10)), ("vectors", PHONE, T)}          # the vectors are behind too, elsewhere
    behind, fresh = pieces(ledger, [doc])
    assert behind.lineage.gaps == (Gap(lineage.STALE),) and [i.seq for i in behind.lineage.inputs] == [1] and PHONE not in repr(behind)
    assert fresh.lineage.complete and fresh.lineage.sources == {SCREEN, PHONE}


def test_a_piece_of_a_segment_has_the_frames_the_ledger_has_now(ledger, monkeypatch):
    doc = ledger.segment("f1", [1, 2])
    ledger.index(doc, 1, text="甲")
    for frames, complete in (([1, 2], True), ([1, 8], False)):       # the second frame has a new version with the same text, and the table of segments is behind
        monkeypatch.setattr(lineage, "_texts", lambda conn, rows: {("search_docs", doc): (1, "甲", frames)})
        [p] = pieces(ledger, [doc])
        assert p.lineage.complete is complete and [i.seq for i in p.lineage.inputs] == ([1, 2] if complete else [1])


def test_the_document_of_an_errand_names_every_record_written_into_it(ledger):
    for seq, id, text in ((11, "e1/1", "订票"), (12, "e1/2", "要靠窗的"), (13, "e2/1", "退票")):
        ledger.add(seq, errand.SOURCE, errand.SAID, id, at(50), payload={"said": text})
    doc, other = ((errand.SOURCE, errand.DOC, i) for i in ("e1", "e2"))
    [(head, title, body)] = errand.docs(ledger, ["e1"])
    ledger.index(doc, head["seq"], text=f"{title}\n{body}")
    assert head["seq"] == 12 and [i.seq for i in trace(ledger, [doc])[doc].inputs] == [11, 12]         # its row names the last one only
    assert affected(ledger, [11]).made_from == (doc,) and affected(ledger, [13]).made_from == (other,)
    [p] = pieces(ledger, [doc])
    assert p.lineage.complete and p.span == (0, len(title) + 1 + len(body))
    ledger.records[11]["payload"] = {"said": "改成退票"}
    assert [g.why for g in pieces(ledger, [doc])[0].lineage.gaps] == [lineage.STALE]


# ───────────── What the assistant remembers ─────────────

def source(kind: str, seq: int | None, t: datetime) -> consent.Used:
    return consent.Used(kind, seq, t.isoformat(), 50)


def test_a_fact_names_what_was_said_and_what_was_used(ledger):
    ledger.add(20, SECRETARY, MESSAGE, "msg-1", at(100))
    ledger.turns = [{"conversation_id": "c", "turn": 1, "message_id": "msg-1"}]
    ledger.add(21, SECRETARY, AUDIT_TYPED, f"{CHECKLIST}/line", at(100))
    fact = ledger.remember(30, FACT, "fact-1", consent.pack({("c", 1), source("mail.message", 7, at(30)), consent.Typed(CHECKLIST, "line")}))
    x = trace(ledger, [fact])[fact]
    assert x.complete and [i.seq for i in x.inputs] == [7, 20, 21] and x.sources == {SECRETARY, MAIL} and not x.within({SECRETARY})
    assert affected(ledger, [7]).made_from == (fact,) and affected(ledger, [1]) == lineage.Affected()


def test_a_fact_he_wrote_himself_has_no_inputs(ledger):
    fact = ledger.remember(30, FACT, "fact-1", None, origin={"by": "written"})
    assert trace(ledger, [fact])[fact].within({SECRETARY}) and affected(ledger, [7]) == lineage.Affected()


@pytest.mark.parametrize(("what", "why", "can", "cannot"), [
    (source(screen.SEGMENT, 1, at(5)), lineage.USED, 2, 6),
    (source(describe.DESCRIPTION, 1, at(5)), lineage.USED, 3, 5),
    (source(summary.HOUR, 1, T), lineage.USED, 5, 7),
    (source(summary.DAY, 1, datetime(2026, 12, 8, tzinfo=UTC)), lineage.USED, 6, 7),
    (consent.Memo(PHONE, "m1"), lineage.VERSION, 4, 1),
    (consent.Errand("e1"), lineage.USED, 11, 12),
    (consent.UNCLEAR, lineage.UNCLEAR, 7, None),
    (consent.LOST, lineage.LOST, 7, None),
], ids=["segment", "description", "hour", "day", "memo with two versions", "errand", "unclear", "lost"])
def test_what_a_memory_does_not_say_stays_open(ledger, what, why, can, cannot):
    """A segment or a summary is remembered by one number, its first frame. That is not the whole answer, and says so."""
    ledger.add(11, errand.SOURCE, errand.SAID, "e1/1", at(50), payload={"said": "订票"})
    ledger.add(12, errand.SOURCE, errand.SAID, "e10/1", at(50), payload={"said": "退票"})
    ledger.remember(30, HABIT, "h", consent.pack({what}))
    doc = SECRETARY, HABIT, "h"
    x = trace(ledger, [doc])[doc]
    assert why in {g.why for g in x.gaps} and not x.within({SCREEN, PHONE, MAIL, SECRETARY, errand.SOURCE})
    assert list(affected(ledger, [can]).unresolved) == [doc]
    assert cannot is None or not affected(ledger, [cannot]).unresolved


def test_a_record_cannot_come_from_a_later_one(ledger):
    ledger.remember(6 + 24, PROACTIVE, "p", None)                     # nothing was kept: everything before it is possible
    ledger.add(40, MAIL, "mail.message", "<b@example.com>", at(300))
    assert list(affected(ledger, [7]).unresolved) == [(SECRETARY, PROACTIVE, "p")]
    assert affected(ledger, [40]) == lineage.Affected()
    ledger.remember(41, HABIT, "h", consent.pack({consent.Memo(PHONE, "m1")}))                     # one of the versions 4 and 5
    ledger.add(42, PHONE, voice.MEMO, "m1", at(20))
    assert (SECRETARY, HABIT, "h") in affected(ledger, [5]).unresolved and (SECRETARY, HABIT, "h") not in affected(ledger, [1, 42]).unresolved
    ledger.add(50, PHONE, voice.MEMO, "m2", at(400))
    late = ledger.remember(60, REMINDER, "r", consent.pack({consent.Memo(PHONE, "m2")}))
    ledger.add(61, PHONE, voice.MEMO, "m2", at(400))                  # a version after the reminder is not a second candidate
    x = trace(ledger, [late])[late]
    assert x.complete and [(i.seq, i.superseded) for i in x.inputs] == [(50, True)]


def test_the_row_of_a_fact_holds_the_fact_and_what_it_came_from(ledger):
    fact = ledger.remember(30, FACT, "fact-1", consent.pack({source("mail.message", 7, at(30))}))
    ledger.index(fact, 30)
    [p] = pieces(ledger, [fact])
    assert [i.seq for i in p.lineage.inputs] == [7, 30] and p.lineage.sources == {SECRETARY, MAIL}
    x = trace(ledger, [fact])[fact]
    assert [i.seq for i in x.inputs] == [7] and not x.within({MAIL})  # made from the mail alone, and still the assistant's own record


@pytest.mark.parametrize("visible", [None, {SECRETARY, MAIL}, {SECRETARY}])
def test_the_row_of_an_older_fact_has_the_sources_of_that_version(ledger, visible):
    """The fact came from a mail, then he wrote it himself. The index still holds the first text."""
    fact = ledger.remember(30, FACT, "fact-1", consent.pack({source("mail.message", 7, at(30))}))
    ledger.index(fact, 30)
    ledger.remember(31, FACT, "fact-1", None, origin={"by": "written"})
    other = ledger.remember(32, FACT, "fact-2", None, origin={"by": "written"})
    ledger.index(other, 32)
    ledger.visible = visible
    [old, new] = pieces(ledger, [fact, other])
    assert new.lineage.within({SECRETARY}) and trace(ledger, [fact])[fact].within({SECRETARY}) and not old.lineage.within({SECRETARY})
    if visible == {SECRETARY}:
        assert [i.seq for i in old.lineage.inputs] == [30] and old.lineage.gaps == (Gap(lineage.HIDDEN, known=True),) and MAIL not in repr(old)
        assert affected(ledger, [7]) == affected(ledger, [999]) == lineage.Affected()
    else:
        assert old.lineage.complete and [(i.seq, i.superseded) for i in old.lineage.inputs] == [(7, False), (30, True)] and old.lineage.within({SECRETARY, MAIL})
        assert affected(ledger, [7]).made_from == (fact,)
    ledger.rows[0]["record_seq"] = 31                                 # the index caught up
    assert pieces(ledger, [fact])[0].lineage.within({SECRETARY}) and affected(ledger, [7]) == lineage.Affected()


def test_an_older_fact_that_is_unclear_stays_unresolved(ledger):
    fact = ledger.remember(30, FACT, "fact-1", consent.pack({consent.UNCLEAR}))
    ledger.index(fact, 30, "chunks")
    ledger.remember(31, FACT, "fact-1", None, origin={"by": "written"})
    assert affected(ledger, [7]).unresolved == {fact: (Gap(lineage.UNCLEAR),)}
    ledger.records[30]["erased"] = True                               # nobody can tell any more what the text in the row came from
    assert list(affected(ledger, [7]).unresolved) == [fact] and not pieces(ledger, [fact])[0].lineage.complete


HIDDEN_THINGS = {
    "memo": consent.Memo(PHONE, "m1"),
    "memo that does not exist": consent.Memo(PHONE, "m9"),
    "errand": consent.Errand("e1"),
    "document of an errand": source(errand.DOC, 11, at(50)),
    "mail": source("mail.message", 7, at(30)),
    "segment": source(screen.SEGMENT, 1, at(5)),
    "description": source(describe.DESCRIPTION, 1, at(5)),
    "hour": source(summary.HOUR, 1, T),
    "day": source(summary.DAY, 1, datetime(2026, 12, 8, tzinfo=UTC)),
}


@pytest.mark.parametrize("name", HIDDEN_THINGS)
def test_a_memory_does_not_tell_what_it_used_that_is_out_of_sight(ledger, name):
    ledger.add(11, errand.SOURCE, errand.SAID, "e1/1", at(50), payload={"said": "订票"})
    ledger.add(12, SECRETARY, MESSAGE, "msg", at(60))
    doc = ledger.remember(30, REMINDER, "r", consent.pack({HIDDEN_THINGS[name]}))
    ledger.index(doc, 30)
    ledger.visible = {SECRETARY}
    lines = [trace(ledger, [doc])[doc], pieces(ledger, [doc])[0].lineage]
    for x in lines:
        assert len(x.gaps) == 1 and x.gaps[0] in (Gap(lineage.HIDDEN), Gap(lineage.HIDDEN, known=True)) and not x.within({SECRETARY})
        assert [i.seq for i in x.inputs] == [30][:len(x.inputs)] and not x.images and not x.process
    assert affected(ledger, [1, 4, 5, 7, 11]) == affected(ledger, [999]) == lineage.Affected()
    got = affected(ledger, [12])                                      # one it may see: only a summary can have been made from that as well
    assert got.made_from == () and got.unresolved == ({doc: (Gap(lineage.HIDDEN),)} if name in ("hour", "day") else {})

    two = ledger.remember(31, REMINDER, "r2", consent.pack(set(HIDDEN_THINGS.values())))
    assert trace(ledger, [two])[two].gaps == (Gap(lineage.HIDDEN),)   # nor how many

    ledger.visible = {SECRETARY, PHONE, SCREEN, MAIL, errand.SOURCE}  # allowed to see all of it: the same answer as without a scope
    allowed = trace(ledger, [doc, two]), affected(ledger, [5]), affected(ledger, [7]), affected(ledger, [2])
    ledger.visible = None
    assert allowed == (trace(ledger, [doc, two]), affected(ledger, [5]), affected(ledger, [7]), affected(ledger, [2]))
    named = {"memo": PHONE, "errand": errand.SOURCE, "document of an errand": errand.SOURCE, "mail": MAIL, "segment": SCREEN, "description": SCREEN}
    assert named.get(name, "") in repr(allowed[0][doc]) and (Gap(lineage.HIDDEN) not in allowed[0][doc].gaps)


def test_a_summary_seen_in_part_is_not_named_and_not_dropped(ledger):
    """The hour was written from the screen and the phone. This caller may see the screen. That a memory used the hour is not said, and a changed frame still finds it."""
    doc = ledger.remember(30, HABIT, "h", consent.pack({source(summary.HOUR, 1, T)}))
    later = ledger.remember(31, HABIT, "h2", consent.pack({source(summary.HOUR, 6, at(60))}))           # an hour from the screen alone
    ledger.visible = {SECRETARY, SCREEN}
    got = trace(ledger, [doc, later])
    assert got[doc].gaps == (Gap(lineage.HIDDEN),) and lineage.HIDDEN not in {g.why for g in got[later].gaps} and got[later].gaps[0].start == at(60)
    assert affected(ledger, [1]).unresolved[doc] == (Gap(lineage.HIDDEN),)
    ledger.visible = None
    assert trace(ledger, [doc])[doc].gaps[0] == Gap(lineage.USED, lineage.MATERIAL, start=T, end=at(70))


# ───────────── The columns, the views, the upgrade ─────────────

ROOT = Path(__file__).resolve().parent.parent


def test_no_query_takes_all_columns_of_a_table_that_has_more_of_them_than_its_view():
    """The same text of a query means the table, or inside authorization.enter the view. PostgreSQL refuses a prepared query whose columns change."""
    star = re.compile(r"SELECT (?:\w+\.)?\*(?:,[^;]{0,200}?)?[\s\"']+FROM (?:\w+\.)?screen_(?:descriptions|summaries)\b")
    assert star.search('"SELECT * FROM screen_summaries') and star.search('"SELECT *, f(a, b) AS s FROM screen_summaries') and star.search('"SELECT d.*" " FROM public.screen_descriptions')
    assert [str(f.relative_to(ROOT)) for f in sorted((ROOT / "local_helper").rglob("*.py")) if star.search(f.read_text())] == []
    given = [f.name for f in sorted((ROOT / "local_helper").rglob("*.py")) if re.search(r"FROM public\.screen_|JOIN public\.screen_", f.read_text())]
    assert given == ["lineage.py", "summary.py"] and "inputs" not in summary._ROW


def test_the_upgrade_adds_one_column_to_two_tables_that_can_be_rebuilt():
    """No table, view or index, and the views of sql/036 stay as they are. The backup inventory (docs/backup-inventory.md) names the new column and
    still counts both tables among those that can be rebuilt."""
    lines = [x for x in (ROOT / "local_helper/sql/037_inputs.sql").read_text().splitlines() if x and not x.startswith("--")]
    tables = [re.fullmatch(r"ALTER TABLE (\w+) +ADD COLUMN inputs jsonb;", x)[1] for x in lines]
    rebuilt = (ROOT / "docs/backup-inventory.md").read_text().split("### 2.2")[1].split("### 2.3")[0]
    assert tables == ["screen_descriptions", "screen_summaries"] and all(f"| `{t}` |" in rebuilt for t in tables)
