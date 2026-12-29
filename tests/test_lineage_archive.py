"""What an output was made from (local_helper/lineage.py), against PostgreSQL: the queries, what the workers record, and the scoped views.

What the module concludes from the rows is tested without a database in tests/test_lineage.py. All data is synthetic, every model is a fake in this process."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import psycopg
import pytest
import testdb
from conftest import email_record, make_eml, note
from psycopg.types.json import Jsonb
from test_screen_descriptions import QWEN, SCREEN, Clock, FakeModel, run, video, worker
from test_screen_summaries import VOICE, bj, said, transcribe_all
from test_voice import FakeAsr, sha

from local_helper import authorization, lineage, query
from local_helper.lineage import Affected, Gap, affected, earlier, pieces, trace
from local_helper.projections import summary, touch
from local_helper.projections.describe import DESCRIPTION
from local_helper.projections.registry import REGISTRY
from local_helper.projections.screen import SEGMENT, bucket_of
from local_helper.projections.summary import DAY, HOUR
from local_helper.projections.voice import TRANSCRIPT
from local_helper.secretary import FACT, MESSAGE, REMINDER, SERVER, SOURCE as SECRETARY, consent, ledger

NOTES, MAIL = "iphone:notes", "mail:me@example.com"


def key(*t: int) -> str:
    return datetime(*t, tzinfo=timezone.utc).isoformat()


FIRST, FIRST_DAY = (SCREEN, HOUR, key(2026, 12, 8, 15)), (SCREEN, DAY, key(2026, 12, 7, 16))           # local 12-08 23:00, and local 12-08
OTHER, OTHER_DAY = (SCREEN, HOUR, key(2026, 12, 8, 16)), (SCREEN, DAY, key(2026, 12, 8, 16))           # local 12-09 00:00, and local 12-09


def seqs(env, ext_id: str) -> list[int]:
    return env.scalar("SELECT array_agg(seq ORDER BY seq) FROM records WHERE ext_id = %s", ext_id)


def look(env, ask, *scope):
    """One read. scope: (sources that may be read, sources whose model output may be read)."""
    with env.pool.connection() as conn, conn.transaction():
        if scope:
            authorization.enter(conn, *scope)
        return ask(conn)


def summaries(docs) -> set:
    return {d for d in docs if d[1] in (HOUR, DAY)}


@pytest.fixture()
def two(env):
    """An hour written from the screen and the phone, an hour of another day from the screen alone, and both days. Returns the frames, the memo, and how to go on."""
    asr = FakeAsr()
    frames = [bj(env, "2026-12-08T15:10:00", "Claude", "Claude", "改签航班 CA938"), bj(env, "2026-12-08T16:05:00", "Mail", "收件箱", "账单")]
    env.w.upload([*frames, said(env, asr, "a", "2026-12-08T15:30:00", ["周五交水电费"])])
    env.project()
    transcribe_all(env, asr)
    clock = Clock("2026-12-09T16:05:00")
    model = FakeModel(clock, loaded=QWEN)
    w = worker(env, model, clock)
    run(env, w)
    [f1], [f2], [memo] = seqs(env, frames[0]["ext_id"]), seqs(env, frames[1]["ext_id"]), seqs(env, "a")

    def again():
        transcribe_all(env, asr)
        run(env, w)
    return f1, f2, memo, asr, again, [f["ext_id"] for f in frames]


def test_a_changed_memo_reaches_its_hour_and_day_and_nothing_else(env, two):
    f1, f2, memo, asr, again, _ = two
    got = look(env, lambda c: trace(c, [FIRST, FIRST_DAY, OTHER, OTHER_DAY]))
    assert {d: [i.seq for i in x.inputs] for d, x in got.items()} == {FIRST: [f1, memo], FIRST_DAY: [f1, memo], OTHER: [f2], OTHER_DAY: [f2]}
    assert all(x.complete for x in got.values())
    assert got[FIRST].sources == {SCREEN, VOICE} and got[FIRST].within({SCREEN, VOICE}) and not got[FIRST].within({SCREEN})
    assert got[FIRST].inputs[1].files == (env.scalar("SELECT audio_sha256 FROM voice_transcripts"),)

    env.w.upload([said(env, asr, "a", "2026-12-08T15:30:00", ["改成去银行办卡"], captured="2026-12-08T15:40:00")])
    old, new = seqs(env, "a")
    assert old == memo and look(env, lambda c: earlier(c, [new])) == [old]
    hit = look(env, lambda c: affected(c, [old]))
    assert summaries(hit.made_from) == {FIRST, FIRST_DAY} and (VOICE, TRANSCRIPT, "a") in hit.made_from and not hit.unresolved
    assert SEGMENT not in {d[1] for d in hit.made_from} and DESCRIPTION not in {d[1] for d in hit.made_from}
    assert "screen_summaries" in hit.behind and not hit.settled       # the projectors have not seen the new version yet
    assert summaries(look(env, lambda c: affected(c, [f2])).made_from) == {OTHER, OTHER_DAY}

    env.project()
    again()
    assert look(env, lambda c: affected(c, [old])) == Affected()      # everything made from the old version is gone
    assert [i.seq for i in look(env, lambda c: trace(c, [FIRST]))[FIRST].inputs] == [f1, new]


def test_a_summary_from_before_the_upgrade_is_unknown(env, two):
    f1, f2, memo, *_ = two
    with env.pool.connection() as conn:
        conn.execute("UPDATE screen_summaries SET inputs = NULL")
    x = look(env, lambda c: trace(c, [FIRST]))[FIRST]
    assert x.inputs == () and {g.why for g in x.gaps} == {lineage.NOT_RECORDED} and not x.within({SCREEN, VOICE})
    hit = look(env, lambda c: affected(c, [memo]))
    assert set(hit.unresolved) == {FIRST, FIRST_DAY} and not summaries(hit.made_from) and not hit.settled


def without(x: dict, memo: int) -> dict:
    """The memo taken out of every field that lists records or files. What is left holds together, and memo_prompt still says that there was one."""
    return {**x, "seqs": [n for n in x["seqs"] if n != memo], **{k: [e for e in x[k] if e[0] != memo] for k in ("files", "cut")}}


@pytest.mark.parametrize("damage", [
    lambda x, memo: {**x, "seqs": [n for n in x["seqs"] if n != memo]},              # files still names it
    without,
    lambda x, memo: {**without(x, memo), "memo_prompt": [x["memo_prompt"][0], []]},
    lambda x, memo: {**x, "seqs": []},
    lambda x, memo: {},
    lambda x, memo: {"at": x["at"]},
    lambda x, memo: {**x, "at": "then"},
    lambda x, memo: {**x, "files": [None]},
    lambda x, memo: {**x, "cut": [[memo]]},
    lambda x, memo: {**x, "images": [{}]},
    lambda x, memo: {**x, "gaps": ["unknown"]},
], ids=["the memo is missing", "the memo is only named next to its prompt", "a prompt for memos and no memo", "no record at all", "empty", "only the time", "a time that is none",
        "a file that is none", "a cut without its place", "an empty picture", "a gap of no kind"])
def test_a_summary_whose_inputs_do_not_hold_together_is_unknown(env, two, damage):
    """Damage to one stored hour, not something the program writes."""
    f1, f2, memo, *_ = two
    rest = [FIRST_DAY, OTHER, OTHER_DAY]
    with env.pool.connection() as conn, conn.transaction(force_rollback=True):
        def put(inputs: dict) -> None:
            assert conn.execute("UPDATE screen_summaries SET inputs = %s WHERE level = 'hour' AND t_start = %s", (Jsonb(inputs), FIRST[2])).rowcount == 1
        whole, hit, other = trace(conn, [FIRST, *rest]), affected(conn, [memo]), affected(conn, [f2])
        assert all(x.complete for x in whole.values()) and summaries(hit.made_from) == {FIRST, FIRST_DAY} and hit.settled        # the same rows, undamaged
        written = conn.execute("SELECT inputs FROM screen_summaries WHERE level = 'hour' AND t_start = %s", (FIRST[2],)).fetchone()["inputs"]
        put(written)                                                  # put back the same way as the damage below, and nothing changes
        assert trace(conn, [FIRST, *rest]) == whole and affected(conn, [memo]) == hit and written["memo_prompt"] == [summary.MEMO_VERSION, [memo]]

        put(damage(written, memo))
        got, now = trace(conn, [FIRST, *rest]), affected(conn, [memo])
        assert got[FIRST].inputs == () and {g.why for g in got[FIRST].gaps} == {lineage.NOT_RECORDED}
        assert not got[FIRST].within({SCREEN}) and not got[FIRST].within({SCREEN, VOICE})
        assert list(now.unresolved) == [FIRST] and set(now.made_from) == set(hit.made_from) - {FIRST} and not now.settled
        assert {d: got[d] for d in rest} == {d: whole[d] for d in rest} and affected(conn, [f2]).made_from == other.made_from   # nothing else changed

        _, row = summary.request(conn, summary._day(conn, date(2026, 12, 8)), "m")         # and the day, written again from that hour
        assert row["inputs"]["gaps"] == [summary.SUMMED] and summary.store(conn, {**row, "summary": "…", "done": [], "open": [], "timeline": []})
        x = trace(conn, [FIRST_DAY])[FIRST_DAY]
        assert not x.complete and memo not in [i.seq for i in x.inputs] and set(affected(conn, [memo]).unresolved) == {FIRST, FIRST_DAY}

        authorization.enter(conn, {SCREEN}, {SCREEN})                 # who may not see the memo is not told of a damaged hour, nor that there is one
        assert trace(conn, [FIRST])[FIRST].gaps == (Gap(lineage.NO_OUTPUT, known=True),) and affected(conn, [memo]) == Affected()
        assert trace(conn, [OTHER])[OTHER] == whole[OTHER]


def test_a_text_written_again_by_the_older_program_is_unknown(env, two):
    """After a return to the program before 037 it writes a text again, with the time, and leaves the column it does not know as it was."""
    f1, f2, memo, *_ = two
    docs = [FIRST, OTHER, (SCREEN, DESCRIPTION, env.scalar("SELECT ext_id FROM records WHERE seq = %s", f1))]
    assert all(x.complete for x in look(env, lambda c: trace(c, docs)).values())
    with env.pool.connection() as conn:
        conn.execute("UPDATE screen_summaries SET summary = '别的', summarized_at = clock_timestamp() WHERE t_start = %s AND level = 'hour'", (FIRST[2],))
        conn.execute("UPDATE screen_descriptions SET what = '别的', described_at = clock_timestamp() WHERE ext_id = %s", (docs[2][2],))
    got = look(env, lambda c: trace(c, docs))
    assert [got[d].complete for d in docs] == [False, True, False] and got[FIRST].inputs == ()
    assert FIRST in look(env, lambda c: affected(c, [memo])).unresolved


def test_reads_and_rewrites_go_on_when_one_connection_changes_what_it_may_see(env, two):
    """The same prepared queries, first on the tables, then on the views, and back. With a column less in the view, SELECT * failed here:
    cached plan must not change result type."""
    f1, f2, memo, *_ = two
    docs, now = [FIRST, FIRST_DAY, OTHER, OTHER_DAY], datetime(2026, 12, 9, 16, 5, tzinfo=timezone.utc)
    start = datetime.fromisoformat(FIRST[2])

    def read(conn):
        return (summary.due(conn, now), summary.to_retry(conn, "hour"), summary.to_retry(conn, "day"), summary.unwritten(conn, None, None, None, None),
                summary.docs(conn.cursor(), SCREEN, bucket_of(start)), query.list_summaries(conn), summary._hours(conn, [start]),
                [p.progress(conn) for p in REGISTRY if p.name in ("screen_descriptions", "screen_summaries")], trace(conn, docs), affected(conn, [f1, memo]), pieces(conn, docs))
    both = {SCREEN, VOICE}
    with psycopg.connect(testdb.DSN, row_factory=psycopg.rows.dict_row) as conn:
        conn.prepare_threshold = 0                                    # prepared at once, not after five times
        for n in range(3):
            got = {}
            for name, scope in (("all", None), ("both", (both, both)), ("one", ({SCREEN}, {SCREEN})), ("no model output", (both, set())), ("again", None), ("both again", (both, both))):
                with conn.transaction():
                    if scope:
                        authorization.enter(conn, *scope)
                    got[name] = read(conn)
                    assert "at" not in [k for r in got[name][5] for k in r] and "'inputs'" not in repr(got[name][:7])        # no reader is handed what a model was given
            assert got["all"] == got["again"] and got["both"] == got["both again"] and got["both"][8] == got["all"][8]
            assert not got["one"][8][FIRST].complete and got["one"][8][OTHER].complete and not any(x.complete for x in got["no model output"][8].values())
            with conn.transaction():                                  # and written again on the same connection
                [period] = summary._hours(conn, [start])
                _, row = summary.request(conn, period, "m")
                assert summary.store(conn, {**row, "summary": f"第 {n} 次", "blocks": [], "entities": []})
            with conn.transaction():
                x = trace(conn, [FIRST])[FIRST]
                assert x.complete and [i.seq for i in x.inputs] == [f1, memo] and conn.execute(summary._HOURS_OF, ("2026-12-08",)).fetchone()["summary"] == f"第 {n} 次"
    assert all(env.r.status()["projections"] for _ in range(7))


def test_a_row_of_an_index_that_is_behind_does_not_get_the_sources_of_the_new_text(env, two):
    f1, *_ = two
    with env.pool.connection() as conn, conn.transaction(force_rollback=True):
        touch(conn, ["search"], SCREEN, bucket_of(datetime.fromisoformat(FIRST[2])))
        got = {(p.table, p.lineage.doc): p.lineage for p in pieces(conn, [FIRST, OTHER])}
    assert got["search_docs", FIRST].gaps == (Gap(lineage.STALE),) and [i.seq for i in got["search_docs", FIRST].inputs] == [f1]
    assert got["chunks", FIRST].complete and got["search_docs", OTHER].complete


def test_a_recording_that_is_gone_from_its_record_is_missed(env, two):
    f1, f2, memo, *_ = two
    docs = [(VOICE, TRANSCRIPT, "a"), FIRST, FIRST_DAY, OTHER]
    with env.pool.connection() as conn, conn.transaction(force_rollback=True):
        assert all(x.complete for x in trace(conn, docs).values())
        conn.execute("DELETE FROM record_blobs WHERE record_seq = %s", (memo,))
        got = trace(conn, docs)
    assert [got[d].gaps for d in docs] == [(Gap(lineage.FILE, known=True),)] * 3 + [()]


def test_a_reminder_does_not_name_what_the_caller_may_not_see(env, two):
    """It came from a memo, and from an hour written from the screen and that memo."""
    f1, f2, memo, *_ = two
    with env.pool.connection() as conn, conn.transaction():
        seen = {"memo": {consent.Memo(VOICE, "a")}, "hour": {consent.Used(HOUR, f1, FIRST[2], memo)}, "other": {consent.Used(HOUR, f2, OTHER[2], memo)}}
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(REMINDER, k, {"text": k, "seen": consent.pack(v)}, ledger.now_ms()) for k, v in seen.items()], 1 << 20)
    a, b, c = docs = [(SECRETARY, REMINDER, k) for k in seen]
    ask = lambda conn: (trace(conn, docs), affected(conn, [f1]), affected(conn, [memo]))      # noqa: E731
    every = {SECRETARY, SCREEN, VOICE}
    got, f, m = look(env, ask)
    assert got[a].complete and [i.seq for i in got[a].inputs] == [memo] and {g.why for g in got[b].gaps} == {lineage.USED} and b in f.unresolved and a in m.made_from
    assert look(env, lambda c: trace(c, docs), every, every) == got

    got, f, m = look(env, ask, {SECRETARY, SCREEN}, {SECRETARY, SCREEN})
    assert got[a].gaps == (Gap(lineage.HIDDEN, known=True),) and got[b].gaps == (Gap(lineage.HIDDEN),) and {g.why for g in got[c].gaps} == {lineage.USED}
    assert VOICE not in repr(got) and f.unresolved[b] == (Gap(lineage.HIDDEN),) and a not in f.unresolved and m == Affected()
    got, *_ = look(env, ask, {SECRETARY}, {SECRETARY})
    assert all(x.gaps[0].why == lineage.HIDDEN and x.inputs == () for x in got.values()) and SCREEN not in repr(got) and "2026" not in repr(got)
    got, *_ = look(env, ask, every, {SECRETARY})                      # the records may be read, that there is a summary of them may not
    assert got[a].complete and got[b].gaps == got[c].gaps == (Gap(lineage.HIDDEN),)


def test_a_scoped_lookup_answers_only_what_the_caller_may_see(env, two):
    f1, f2, memo, *_ = two
    every = lambda c: (trace(c, [FIRST, FIRST_DAY, OTHER]), affected(c, [f1, memo]))      # noqa: E731
    both = {SCREEN, VOICE}
    assert look(env, every, both, both) == look(env, every)

    seen, hit = look(env, every, {SCREEN}, {SCREEN})
    assert [g.why for g in seen[FIRST].gaps] == [lineage.NO_OUTPUT] and seen[OTHER].complete
    assert {d[0] for d in hit.made_from} == {SCREEN} and not summaries(hit.made_from) and not hit.unresolved
    assert look(env, lambda c: affected(c, [memo]), {SCREEN}, {SCREEN}) == look(env, lambda c: affected(c, [10**9]), {SCREEN}, {SCREEN}) == Affected()
    seen, hit = look(env, every, both, set())                         # the records may be read, what a model wrote from them may not
    assert not any(x.complete for x in seen.values()) and {d[1] for d in hit.made_from} <= {SEGMENT, "voice.memo"}
    assert look(env, lambda c: affected(c, [f1, memo]), set(), set()) == Affected()
    assert env.scalar("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public_visible' AND column_name = 'inputs'") == 0


def test_every_row_in_the_indexes_can_be_traced(env, two):
    f1, f2, memo, *_ = two
    with env.pool.connection() as conn:
        docs = [tuple(r.values()) for r in conn.execute("SELECT source_id, kind, ext_id FROM search_docs UNION SELECT source_id, kind, ext_id FROM chunks")]
        got = pieces(conn, docs)
    assert {SEGMENT, DESCRIPTION, HOUR, DAY, TRANSCRIPT} <= {p.lineage.doc[1] for p in got} and {p.table for p in got} == {"search_docs", "chunks"}
    assert all(p.lineage.complete and p.span for p in got), [p for p in got if not p.lineage.complete]
    hour = [p for p in got if p.lineage.doc == FIRST]
    assert {p.table for p in hour} == {"search_docs", "chunks"} and all([i.seq for i in p.lineage.inputs] == [f1, memo] for p in hour)
    with env.pool.connection() as conn:
        conn.execute("UPDATE search_docs SET body = body || '。' WHERE kind = %s AND ext_id = %s", (HOUR, FIRST[2]))
        old = {p.table: p.lineage for p in pieces(conn, [FIRST])}
    assert old["chunks"].complete and [g.why for g in old["search_docs"].gaps] == [lineage.STALE] and [i.seq for i in old["search_docs"].inputs] == [f1]


def test_a_description_names_its_video_file(env):
    frame = bj(env, "2026-12-08T13:00:00", "Preview", "图", "一张图", None)
    env.w.upload([frame])
    mp4 = video(env, [("2026-12-08T13:00:00", "red")])
    env.w.upload([mp4])
    env.project()
    clock = Clock("2026-12-08T14:30:00")
    run(env, worker(env, FakeModel(clock, loaded=QWEN), clock))
    [f], [v] = seqs(env, frame["ext_id"]), seqs(env, mp4["ext_id"])
    doc = SCREEN, DESCRIPTION, frame["ext_id"]
    hour = SCREEN, HOUR, key(2026, 12, 8, 13)
    got = look(env, lambda c: trace(c, [doc, hour]))
    assert got[doc].complete and [i.seq for i in got[doc].inputs] == [f, v] == [i.seq for i in got[hour].inputs]
    assert got[doc].images == ({"seq": f, "sha256": sha(mp4), "frame": 0, "video": v},)
    assert set(look(env, lambda c: affected(c, [v])).made_from) == {doc, hour}
    # Without the video record, which files still names; with a picture that is none; and without any record
    for damaged in ("jsonb_set(inputs, '{seqs}', to_jsonb(frame_seqs))", "jsonb_set(inputs, '{images}', '[{}]')", "NULL"):
        with env.pool.connection() as conn, conn.transaction(force_rollback=True):
            conn.execute(f"UPDATE screen_descriptions SET inputs = {damaged}")
            hit = affected(conn, [v])
            [period] = summary._hours(conn, [datetime.fromisoformat(hour[2])])
            _, row = summary.request(conn, period, "m")
        assert hit.made_from == (hour,) and [g.why for g in hit.unresolved[doc]] == [lineage.NOT_RECORDED]
        assert row["inputs"]["gaps"] == [summary.DESCRIBED] and v not in row["inputs"]["seqs"]      # the hour, if it were written again now


def test_an_earlier_frame_whose_text_was_left_out_is_an_input(env):
    """Two visits to one window. The second shows a line of the first again, and the model is only given the new one."""
    frames = [bj(env, "2026-12-08T13:00:00", "Mail", "收件箱", "账单到期"), bj(env, "2026-12-08T13:20:00", "Mail", "收件箱", "账单到期\n改签成功"),
              bj(env, "2026-12-08T13:40:00", "Notes", "清单", "买牛奶")]
    env.w.upload(frames)
    env.project()
    clock = Clock("2026-12-08T13:55:00")
    run(env, worker(env, FakeModel(clock, loaded=QWEN), clock))
    a, b, c = (seqs(env, x["ext_id"]) for x in frames)
    docs = [(SCREEN, DESCRIPTION, x["ext_id"]) for x in frames]
    got = look(env, lambda conn: trace(conn, docs))
    assert [[(i.seq, i.spans) for i in got[d].inputs] for d in docs] == [[(a[0], None)], [(a[0], ()), (b[0], ((5, 9),))], [(c[0], None)]]
    assert all(x.complete for x in got.values()) and set(docs) & set(look(env, lambda conn: affected(conn, a)).made_from) == set(docs[:2])


def test_fragments_vectors_and_events_name_one_version(env):
    text = "".join(chr(0x4E00 + i * 7 % 5000) for i in range(9000))
    ld = {"@context": "http://schema.org", "@type": "FlightReservation", "reservationNumber": "ABC123", "underName": {"@type": "Person", "name": "ZHANG SAN"},
          "reservationFor": {"@type": "Flight", "flightNumber": "38", "airline": {"@type": "Airline", "name": "British Airways", "iataCode": "BA"},
                             "departureAirport": {"@type": "Airport", "name": "London Heathrow", "iataCode": "LHR"}, "departureTime": "2027-01-20T16:30:00+00:00",
                             "arrivalAirport": {"@type": "Airport", "iataCode": "PEK"}, "arrivalTime": "2027-01-21T09:40:00+08:00"}}
    html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><p>Thanks for booking</p></body></html>'
    mail, blobs = email_record(env.w, make_eml("Booking confirmation", "Thanks for booking", html=html), source=MAIL)
    env.w.upload([note("n1", text), note("n2", "别的一条")])
    env.w.upload([mail], blobs)
    env.project()
    [n1], [n2], [m] = seqs(env, "n1"), seqs(env, "n2"), seqs(env, mail["ext_id"])
    with env.pool.connection() as conn:
        rows = {(r["tab"], r["part"]): r["text"] for r in conn.execute("SELECT 'search_docs' AS tab, seg AS part, body AS text FROM search_docs WHERE ext_id = 'n1'"
                                                                       " UNION ALL SELECT 'chunks', ordinal, text FROM chunks WHERE ext_id = 'n1'")}
        got = pieces(conn, [(NOTES, "note", "n1")])
        [event] = [p for p in pieces(conn, [(MAIL, "email", mail["ext_id"])]) if p.table == "events"]
        cached = {r["text_sha256"] for r in conn.execute("SELECT text_sha256 FROM embed_cache")}
    assert {(p.table, p.part): text[slice(*p.span)] for p in got} == rows and len(rows) > 5
    assert all([i.seq for i in p.lineage.inputs] == [n1] and p.lineage.complete for p in got) and {p.text_sha256 for p in got if p.table == "chunks"} <= cached
    assert [i.seq for i in event.lineage.inputs] == [m] and event.lineage.inputs[0].files == (sha(mail),) and event.made_by.startswith("events_jsonld@")
    assert look(env, lambda c: affected(c, [n1])) == Affected(made_from=((NOTES, "note", "n1"),))
    assert look(env, lambda c: affected(c, [m])).made_from == ((MAIL, "email", mail["ext_id"]),)


def test_a_remembered_fact_names_the_versions_it_used(env):
    env.w.upload([note("n1", "周五交报告"), note("n2", "买牛奶")])
    with env.pool.connection() as conn, conn.transaction():
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(MESSAGE, "msg-1", {
            "conversation_id": "c-1", "message_id": "msg-1", "turn": 1, "text": "记住周五交报告", "sent_ms": ledger.now_ms()}, ledger.now_ms())], 1 << 20)
    env.project()                                                     # chat_turns knows which message the turn was
    [n1], [n2], [said_] = seqs(env, "n1"), seqs(env, "n2"), seqs(env, "msg-1")
    with env.pool.connection() as conn, conn.transaction():
        t = conn.execute("SELECT t_event FROM records WHERE seq = %s", (n1,)).fetchone()["t_event"].isoformat()
        facts = {"known": {("c-1", 1), consent.Used("note", n1, t, said_)}, "open": {consent.UNCLEAR}}
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(FACT, k, {"line": k, "origin": {"by": "said", "conversation_id": "c-1", "turn": 1}, "status": "active",
                                                                            "seen": consent.pack(v)}, ledger.now_ms()) for k, v in facts.items()], 1 << 20)
    known, unclear = (SECRETARY, FACT, "known"), (SECRETARY, FACT, "open")
    x = look(env, lambda c: trace(c, [known]))[known]
    assert x.complete and [i.seq for i in x.inputs] == [n1, said_] and x.sources == {NOTES, SECRETARY}
    hit = look(env, lambda c: affected(c, [n1]))
    assert known in hit.made_from and list(hit.unresolved) == [unclear]
    assert known not in look(env, lambda c: affected(c, [n2])).made_from
    # He writes the fact himself. An index that has not read that yet still holds the first text, and that one came from the note.
    env.project()
    with env.pool.connection() as conn, conn.transaction():
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(FACT, "known", {"line": "known", "origin": {"by": "written"}, "status": "active",
                                                                                  "seen": consent.pack(set())}, ledger.now_ms())], 1 << 20)
        first = conn.execute("SELECT min(seq) AS n FROM records WHERE ext_id = 'known'").fetchone()["n"]
        conn.execute("DELETE FROM search_docs WHERE ext_id = 'known'")
        conn.execute("INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, body, tokens) VALUES (%s, %s, 'known', 0, %s, now(), 'known', '')", (SECRETARY, FACT, first))
    old = lambda c: [p.lineage for p in pieces(c, [known]) if p.table == "search_docs"]      # noqa: E731
    assert look(env, lambda c: trace(c, [known]))[known].within({SECRETARY})
    [row] = look(env, old)
    assert row.complete and [i.seq for i in row.inputs] == [n1, said_, first] and known in look(env, lambda c: affected(c, [n1])).made_from
    [row] = look(env, old, {SECRETARY}, {SECRETARY})
    assert [i.seq for i in row.inputs] == [said_, first] and [g.why for g in row.gaps] == [lineage.HIDDEN] and not row.within({SECRETARY}) and NOTES not in repr(row)


def test_a_fact_with_a_source_out_of_sight(env):
    env.w.upload([note("n1", "周五交报告")])
    [n1] = seqs(env, "n1")
    with env.pool.connection() as conn, conn.transaction():
        t = conn.execute("SELECT t_event FROM records WHERE seq = %s", (n1,)).fetchone()["t_event"].isoformat()
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(FACT, "known", {"line": "known", "origin": {"by": "written"}, "status": "active",
                                                                                  "seen": consent.pack({consent.Used("note", n1, t, n1)})}, ledger.now_ms())], 1 << 20)
    known = SECRETARY, FACT, "known"
    hidden = look(env, lambda c: trace(c, [known]), {SECRETARY}, {SECRETARY})[known]
    assert hidden.inputs == () and [g.why for g in hidden.gaps] == [lineage.HIDDEN] and not hidden.within({SECRETARY}) and NOTES not in repr(hidden)


def test_the_upgrade_keeps_the_rows_and_says_nothing_about_them(env):
    with testdb.upgrading("037") as (conn, finish):
        conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, what, model, prompt, image_width, image_seqs, took_ms)"
                     " VALUES ('x', 'x', '{1,2}', now(), now(), 'x', 'm', 'p', 1920, '{1}', 1)")
        conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, model, prompt, took_ms)"
                     " VALUES ('x', 'hour', now(), now(), '2026-12-08', 480, 1, 'b', 'x', 'm', 'p', 1)")
        finish()
        assert [conn.execute(f"SELECT inputs, what_ FROM (SELECT inputs, {c} AS what_ FROM {t}) x").fetchall() for t, c in (("screen_descriptions", "what"), ("screen_summaries", "summary"))] \
            == [[{"inputs": None, "what_": "x"}]] * 2
