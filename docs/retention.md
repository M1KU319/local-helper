# Retention preview: what the archive takes, and what a shorter retention would leave out

```bash
local-helper retention --device dev_example --keep-since 2026-12-01
```

It prints JSON and changes nothing: no file, record, rule, or permission. Every original stays until you erase it yourself ([erasure](删除.md)).

| Option | Meaning |
|---|---|
| `--device` | required. The preview tells what this device may read ([authorization](authorization.md)) |
| `--source`, `--kind` | only this source, only this kind. `--kind` can be repeated |
| `--from`, `--to` | event time, start included, end excluded. Local time without a zone |
| `--keep-since` | a scenario. Can be repeated |

`coverage` is the same report as [`GET /v1/coverage`](protocol.md#覆盖), so an item counts in the part of the time where its current version lies, and at most 100 pairs of source and kind are told (`truncated`).

## Measured, estimated, or unknown

| Number | Basis | What it is |
|---|---|---|
| `references`, `referenced_bytes` | counted in the ledger | links from records to files, older versions included. A file counts again with every link |
| `files`, `recorded_bytes` | counted in the ledger | each file once, at its recorded length |
| `stored` | measured on disk | what the file system allocated for these files |
| `sparse` | measured on disk | files with less allocated than their length: with holes, or compressed by the file system |
| `lacking` | measured on disk | files that are not there, have another length, or are no regular file of the store: a folder, a link, or anything behind a folder that leads out of it. They are not in `stored` |
| `lines` | estimated | the text of the entries, before compression. The ledger and the sealed batches each hold it |
| `batches.stored` | unknown | a sealed batch is one compressed file and can hold several sources. No part of its size is told, whoever asks, also if all its lines are from one source ([below](#how-large-the-sealed-batches-are)) |
| `derived` | estimated | rows made from these whole sources, whatever kind or time was asked for |
| `derived` with `rows: null` | unknown | what models wrote, if one of these sources may be analyzed at no destination ([below](#what-is-refused)) |

**Files are looked up, not read.** The preview goes by name, type, and length. It does not see that the content of a file changed while its length stayed: such a file counts in `stored`, and its item as `present`. A [backup](backup-inventory.md) reads every file and checks its fingerprint.

Not in any number: indexes, free space in the database, the cache of vectors, and blocks that the file system shares with copies or snapshots.

`groups` separates what arrives at a high rate: `screen` (every `screen.*` kind) and `tool` (`errand.step`, `errand.page`). A new kind of tool output counts as `other` until it is added to `TOOL` in `retention.py`. Two groups, pairs, or parts of the time can use one file, so their numbers do not add up.

What `./do` writes is text and names no file. So `tool` shows in `records` and `lines`, and in a scenario only in `older_records`: how much disk space it takes is not told. The records of tool calls (`tool_operations` and the tables that belong to it) hold references and no content, and are in no number.

### How large the sealed batches are

One compressed file can hold lines that a device may read beside lines that it may not, so no part of its size belongs to one device. The preview therefore gives no size, and has no option that shows a total. A verified [backup](backup-inventory.md) already lists the size of every batch in the archive, under `inventory.batches` of its `manifest.json`:

| Number | Basis | What it is |
|---|---|---|
| `snapshot_byte_size` | measured | the length of the compressed file, read to its end and checked by its fingerprint when the backup was made |
| `recorded_byte_size` | recorded | the length when it arrived. After an erasure the file is written anew, usually shorter |

These are lengths, not what the file system allocates as in `stored`, and they are as old as the backup. The list covers every source and names none. It is for whoever keeps the backup, who can add the lengths up: they cannot be split by source or by device, and the preview neither reads nor repeats them. `stored_bytes` in the backup's report is not the size of the batches: it is everything in the backup together.

## Is the original here? How far back does the source go?

These are two questions, and neither answers the other.

`originals` counts the current items by what is held here of their current version. The original of an item is its entry. For an `email`, `photo`, `screenshot`, `screen.video`, or `voice.memo` it is the file with the role `original`: the entry only describes it, and the [protocol](protocol.md) gives each of them such a file without a condition.

| State | Meaning |
|---|---|
| `present` | the original, and every file the entry names |
| `partial` | the original, but not all of these files, or its image was erased |
| `derived_only` | the original is a file, and none is here. Text of this item that this device may read is in the index |
| `missing` | the same, without any such text |

- An entry of these five kinds that never named its file, or names only an attachment, has no original here. A file of an older version is not the original of the current one. It still counts in `files`.
- The text can be from the file or from the entry, such as the subject of a letter. Which of the two is not told. A recording has no text of its own, because words and descriptions belong to its frames. So it is never `derived_only`.
- Any other kind counts as `present` if its entry names no file: the ledger cannot know that a file is missing. This applies to a frame whose picture is in a recording, a shared item, a `git.commit` without its raw object, and any new kind. The five are `FILE_ONLY` in `retention.py`.

`again` is what the collectors stated about the streams of this source and this kind ([collector contract](collector-contract.md#state-what-was-read)). It says nothing about the whole source: under one source, `screen.frame` can be `stated` while `screen.video` is `not_now`. A stream that states no kind is not in it, because nobody knows what it delivers.

| State | Meaning |
|---|---|
| `stated` | the last try could read each of these streams, and each stated how far back the source goes. `since` is the time that all of them reach |
| `not_now` | the last try could not read one of them, one stands still, or you do not let the source be collected |
| `unknown` | one of them did not state how far back, or no collector stated anything about this kind |

`loss_stated` is about the same streams:

| Value | Meaning |
|---|---|
| `true` | one of them states a `lost` gap in the part of the time that was asked for, or a number of lost items, whenever they were. Uncertainty beside it does not change that |
| `null` | none does, but the `lost` of one proves no number: it is marked `unknown` or `unproven`, or cannot be read. Perhaps nothing was lost. `lost_items` in `coverage` is null, too |
| `false` | no loss is stated. That does not prove that nothing was lost |

**Whether the source can still give one item, version, or file is unknown.** It may have changed or deleted the item since, and no statement is about certain bytes. So the preview never counts what could be fetched again, however far back the source goes. Before you rely on a source instead of the copy here, look there.

## Scenarios

`keep_everything` is always there and leaves out nothing. Each `--keep-since` adds two: `screen_and_tool_since` is about those two groups only, `everything_since` about all that was asked for.

- `older_records`: the current items before that time. An item that was deleted at the source is not counted, but its files are in `left_out`.
- `left_out`: files that only older items use, all their versions included. A file that a newer item, another group, or any other record this device may read still uses is not in it.
- **`left_out` is an upper bound.** Something this device may not read can use the same file. The preview says so every time, and never whether it is the case.
- It does not say how much smaller the batches, the ledger, or the index would get.

## What is refused

The preview is not shown at all, with the reason in one sentence and without a name:

- the device is not known or was revoked
- the source is not there, or this device may not read it: one answer for both
- the file store, or its `tmp/`, is not there or cannot be read. Its files are not counted as lacking, and nothing is created in its place
- while it was made, something was erased, or a permission it rests on changed or ran out. Run it again

It rests on:

- `access` for every source this device may read, because one you did not ask about can keep a file
- whether each of these sources may still be analyzed at any destination, because it can be part of a summary. On another machine that needs `disclose`, too. If you withdraw `analyze` for one destination and another one is left, what models wrote stays readable and this preview is shown. If you withdraw the last one meanwhile, this preview is refused, and the next one has `rows: null`
- `collect` and `retain` for the sources it tells about

Any other change withholds nothing.

All of this is compared once more in a final decision right before the preview is handed over. While that decision is made, the device cannot be revoked, and no permission or erasure can be recorded: `local-helper revoke` for this device waits until it is done, for other devices it does not. While the numbers are put together, nothing waits. What you withdraw after the final decision applies to the next preview and does not recall this one.

While an erased part of a recording is being encoded again, that recording can count as `lacking` and `missing` for about a minute.

## Check it

```bash
PYTHONPATH=. python -m pytest --noconftest -q tests/test_retention.py
```

`tests/test_retention_ledger.py` needs the isolated database from the [offline verification guide](../README.md#offline-verification). Both use invented data only.
