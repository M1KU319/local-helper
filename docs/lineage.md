# Lineage: what an output was made from

`local_helper/lineage.py` answers three questions. It only reads, and it calls no model.

| Call | Answer |
|---|---|
| `trace(conn, docs)` | for each document: the record versions it was made from, and by which program, prompt, and model |
| `pieces(conn, docs)` | its rows in full text, vectors, and events: which characters each one holds, and where they came from |
| `affected(conn, seqs)` | the outputs made from these record versions, and separately those that cannot be ruled out |

A document is named as in search results: `(source_id, kind, ext_id)`. A record version is `records.seq`. A version never changes, so its number also fixes its content.

Nothing calls this module yet. No route, tool, or command returns a lineage.

## Where the answer comes from

| Output | Evidence |
|---|---|
| Screen segment | `screen_segments.frame_seqs` |
| Screen description | `screen_descriptions.inputs`: the frames, the image files, the video records they came from, and earlier frames that text was left out for |
| Hour or day summary | `screen_summaries.inputs`: everything behind the text the model was given, down to frames, memos, recordings, and video records |
| Transcript | `voice_transcripts.record_seq` and `audio_sha256` |
| Errand document | written again from the ledger |
| Remembered fact, habit, reminder, message from the assistant | the sources in its record (`seen`) |
| Everything else in full text, vectors, or events | the record its row names |

`inputs` is new (`sql/037`). It is written in the same statement as the text.

**When `inputs` counts.** `describe.recorded()` decides this, for `trace()`, `pieces()`, and `affected()`, and when an hour or day is written from earlier texts. All of these must hold:

- It has the shape that `describe.Stored` declares: every field, no other field, and entries of the right types.
- Its time is the time of the row's text.
- It does not contradict itself or its row. Every record named in `files`, `cut`, `left_out`, or `memo_prompt` is in `seqs`, and every image's file is in `files`. The frames of a description and the first record of an hour are in `seqs`, and the images are those in `image_seqs`. A description has no `gaps`: it is written from records, not from another text.

Otherwise all of `inputs` counts as unknown (`not_recorded`), and so does the part it played in an hour or day written from it later. Other documents in the same call are not affected. The missing record is not filled in: if one is missing, others can be too.

**Memos.** An hour written with memos keeps `memo_prompt`: the version of the prompt for memos, together with the numbers of the memos it was given. So the record cannot say that a memo was used without saying which one. `trace()` shows only the version.

An empty `seqs` can be right for a day. If all its hours failed and no frames were counted, no text of a record went in.

**Characters.** `spans` are positions in the frame's original text, or in a memo's transcript. No `spans` means all of the text was used. An empty `spans` means none of it was: only the time and window counted, or the frame is the reason a repeated line was left out.

**Files.** A file counts as evidence only while the record it was read from still lists it. That is checked in the ledger, not on the disk.

**Rows in an index.** A row of a remembered fact has the sources of the version it holds, even if a newer version came from somewhere else. A row of a segment, description, summary, transcript, or errand has the document's sources only when its text matches and its index has nothing left to read there.

## When something is not known

The lineage then has a gap. It never just lists fewer inputs.

- `complete` is false, and `within(sources)` is false for every set of sources. So a gap cannot be used to grant access.
- A gap says what it can stand for: kinds, a source, a record, a time. `affected()` lists the output under `unresolved` when a changed record fits.

| Gap | Meaning |
|---|---|
| `not_recorded` | the text, or a text it was written from, has no usable `inputs`: never recorded, left from an earlier text, incomplete, of another shape, or contradictory |
| `file` | a file that was read is no longer attached to the record it was read from |
| `used` | a memory names a segment, a summary, or an errand, not every record behind it |
| `version` | the record is known, but not which version was read |
| `unclear`, `lost` | the assistant noted that it could not tell, or that a source was erased |
| `stale` | an index row that is not known to hold the document as it is now |
| `hidden` | an input this caller cannot see, or that does not exist. The answer is the same for both |
| `erased` | the content of an input was erased |
| `no_output` | there is no such document for this caller |

## After a change

```python
old = lineage.earlier(conn, [new_seq])     # the versions the new one came after
hit = lineage.affected(conn, old)
```

- `made_from` is exact: each of these used one of the versions.
- `unresolved` lists the others that could have, with the gaps that leave it open.
- `behind` names projectors that still have something to process. Their rows can hold older text.
- `settled` is true when `unresolved` and `behind` are both empty. Only then is `made_from` the whole answer.

## Permissions

Lineage decides no permission. Inside `authorization.enter` it sees only what that caller may see ([authorization](authorization.md)). A record out of sight is answered like one that does not exist.

A `hidden` gap gives no number, name, source, time, or count. A memory that used an hour or a day names it only if the caller may see every source with a screen frame or memo in that time, the rule that already decides whether a summary is shown. Otherwise the gap can stand for any record, so `affected()` lists the memory under `unresolved` instead of dropping it.

`within()` compares names of sources. It does not say whether those sources are permitted now.

## Limits

- Summaries and descriptions written before the upgrade stay unknown until they are written again. The upgrade rewrites none of them.
- The check of `inputs` finds contradictions, not every omission. If a record or file is missing and no other field or column checked above names it, the lineage looks complete. A day has no `memo_prompt`, so a memo missing from its `seqs`, `files`, and `cut` alike is not noticed.
- The check does not compare the content of `inputs` with the ledger. A wrong number of the right type passes. If there is no such record, the answer has a `hidden` gap.
- A later version that adds a field to `inputs` has to add it to `describe.Stored`. Until then its rows count as unknown.
- A day written before one of its hours was damaged keeps its own `inputs`, and they still count.
- A record that arrives later is not an input of what was written before it. The projectors notice that a summary is out of date by its `basis`, as before.
- `inputs` describes the run that wrote the text. A rebuild can record other inputs, for example an earlier frame that had not arrived the first time.
- A changed earlier frame makes `affected()` list a description, but no projector writes that description again because of it.
- When a prompt was too long and only listed the longest segments, the frames of the others are still inputs. They are listed in `left_out`.
- When Screenpipe's video file is replaced after an erase, descriptions of its other frames get a `file` gap: the file they were written from is gone.
- `affected()` looks at everything the assistant remembered after the oldest version asked about, so asking about a very old record takes longer.
- For each changed frame, memo, or video record, `affected()` traces every summary within about a day of it, usable `inputs` or not. Asking about records from many days at once reads many summaries.

## Going back

**Do not run the program from before `sql/037` on the upgraded database.** The migration rebuilds no table and changes no view or projector version, but this combination is not supported.

**Why reads fail.** The tables now have `inputs`, the views in `public_visible` do not. The older summary code reads with `SELECT *`. When one connection runs the same prepared query first on the table and then, inside `authorization.enter`, on the view, PostgreSQL refuses it: `cached plan must not change result type`. The current code names its columns.

This was reproduced on PostgreSQL 18 with synthetic data, the actual older summary module, and `prepare_threshold=0`: `_HOURS_OF` failed on going from full to scoped reads. The current code passes the same control. The control does not cover other queries of the older program. By default psycopg prepares a query only after several runs, so a short trial without the error proves nothing.

An older process that is still running when the migration is applied is the same combination. Stop every service before `local-helper migrate`, and start only the current version afterwards. The older program does not notice a newer migration, so nothing stops it from starting.

**What is known about older writes.** Only this is tested: a row that got a new text and a new time but kept its old `inputs` counts as unknown. The test makes that change in SQL and does not run the older program. `describe.recorded()` compares the row's time with the one inside `inputs`. It treats a row without `inputs` the same way, and `trace()` reports both as `not_recorded`. This keeps old evidence from being taken for the new text. It does not make the older program safe to run.

**Planning a return.** There is no automatic downgrade. Dropping the columns is not a way back.

1. Stop all services and collectors. Keep the upgraded database and files unchanged.
2. The operator picks a complete backup from before the upgrade, and reviews what was recorded, erased, or withdrawn since. None of that is in the backup.
3. Restore it, database and files together, into a separate empty environment with the older version. Follow [After restoring a backup](authorization.md#after-restoring-a-backup) before starting any service.
4. The operator checks the result and decides whether to switch. Without such a backup, stay on the current version.

## Check it

```bash
python -m pytest --noconftest -q tests/test_lineage.py        # no database
python -m pytest -q tests/test_lineage_archive.py             # the isolated test database
```

The second file needs the database from the [offline verification guide](../README.md#offline-verification). Both use synthetic data and fake models only.
