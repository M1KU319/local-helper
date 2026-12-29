# Authorization: what each source may be used for

Every source has five separate permissions. None of them implies another. Without a decision the answer is no.

| Activity | Allows | Decided for |
|---|---|---|
| `collect` | accepting data from the source | this machine |
| `retain` | keeping it: the ledger, the sealed batch, the files | this machine |
| `analyze` | giving it to a model, embeddings included | the destination the model runs at |
| `access` | returning it to a device | one device, or `*` for every device |
| `disclose` | letting it leave this machine | the destination it goes to |

A model on another machine needs both `analyze` and `disclose` for that machine.

The archive has nowhere to put data it may not keep, so an upload needs both `collect` and `retain`.

## Destinations

A destination is where the data really ends up, not the address it is sent to first.

| Destination | Meaning |
|---|---|
| `this-machine` | a program on this Mac that passes nothing on |
| `lan:<name>` | a machine on the local network, under a name you choose |
| `external:<host>` | a service on the internet |

- A public address is always `external:<host>`.
- An address on this Mac (`127.0.0.1`, `localhost`) or on the local network is unknown until you declare what is behind it. Until then no approval applies to it.
- If a local port forwards to another machine or to a cloud service, declare that machine or service.
- Each address with its port is declared separately. `localhost:8080` and `127.0.0.1:8080` are two addresses.

## Matrix

What a request needs, by where the data goes:

| Request | This machine | Approved LAN machine | External service |
|---|---|---|---|
| Accept an upload | `collect` + `retain` | – | – |
| Tell a collector its bookmark, or accept a new one | `collect` + `retain`, and the source is not closed to the device (see below) | – | – |
| Embeddings, screen descriptions, summaries, transcripts, name scan | `analyze` | `analyze` + `disclose` for that machine | `analyze` + `disclose` for that host |
| Answer with a model | `analyze` | `analyze` + `disclose` for that machine | `analyze` + `disclose` for that host |
| Call an external tool, such as Gmail or a website, after reading a source | – | `disclose` for that machine | `disclose` for that host |
| Read through `/v1/*` or `/v1/tools` | `access` for the device | `access` for the device | `access` for the device |

A collector continues at the bookmark the server keeps, so it is told the bookmark, count, and last times of a source it may deliver. It needs no `access` for that. The source is closed to its device, and the bookmark withheld, when one of these applies:

- a `deny` for `access` covers the source and the device, also one for `*`
- the `access` decision that applies was withdrawn or has expired, and it names the source or the device

So `deny` or `revoke` for `access` with `*` as the device also stops the collector of that source. To hide a source from readers while it is still collected, decide `access` for each reading device, or allow the collector's device by name after a `revoke`. A `deny` for `*` cannot be excepted. Withdrawing a decision for `*` and `*` closes nothing by itself, because that is also how a general `deny` is lifted.

An external tool states the address it sends to. In the App, every source used so far in that turn needs `disclose` there, including the assistant's own two (see Upgrading). A tool that states no address cannot be called once something personal was read. The user still confirms each action as before.

An hour or day summary draws on several sources. It is written, embedded, and shown only if every one of them is permitted.

## Which decision applies

1. A `deny` in force always wins, whether it names the source or `*`.
2. Otherwise the most specific decision applies: this source and this party, this source and `*`, `*` and this party, `*` and `*`.
3. An approval that was revoked or has expired is not replaced by a general approval.

A refusal gives its reason: `not_authorized`, `denied`, `expired`, `revoked`, or `undeclared_destination`.

Decisions are read again at every check, so a change applies to the next request. Work already under way checks once more before it stores an answer. A request that has already left cannot be recalled.

## Commands

Only these commands record decisions. No HTTP route, tool, record, or model answer can. A recovery rehearsal (`local-helper rehearse`) refuses everything in the separate database it restores into. It cannot approve anything, and it does not touch the decisions of your archive.

The assistant also reads your words for a wish to keep something on this Mac. That is its interpretation, not a decision:

| | Your decision | The assistant's interpretation |
|---|---|---|
| Made by | the commands below | the local model, from what you write or say |
| Stored in | `permissions` | the ledger, in the assistant's own records |
| Applies to | the source, in every conversation | what you said there, that turn or conversation, and the private topics it names |
| Can allow something | yes | no, it can only hold back |
| Shown in a turn as | `stay: disclosure` | another reason, such as `stay: now` or `stay: scope` |

If the assistant misses such a wish, your decisions still apply. To be certain that a source is never sent to a model or service elsewhere, use `deny` for `disclose`.

Show the decisions, and where the configured models are:

```bash
local-helper permission list
```

Accept and keep a source:

```bash
local-helper permission allow iphone:notes collect
```

```bash
local-helper permission allow iphone:notes retain
```

Let one device read it, or every device (`*`). `local-helper token` prints the id of a new device, and `local-helper secretary devices` lists the paired Apps:

```bash
local-helper permission allow iphone:notes access dev_example
```

Say what is behind an address, then approve that destination:

```bash
local-helper destination declare http://127.0.0.1:8080 lan:model
```

```bash
local-helper permission allow iphone:notes analyze lan:model
```

```bash
local-helper permission allow iphone:notes disclose lan:model
```

Approve for a limited time, refuse, or withdraw:

```bash
local-helper permission allow iphone:notes disclose external:api.example.com --until 2027-01-31T18:00
```

```bash
local-helper permission deny iphone:health disclose '*'
```

```bash
local-helper permission revoke iphone:notes analyze lan:model
```

`*` as the source means every source, including ones added later. An approval for `analyze` or `disclose` always names one destination.

Decisions are added, never changed or removed. The newest one for the same source, activity, and party applies.

## Upgrading

The migration keeps what was already working on this Mac and approves nothing else.

| | After the upgrade |
|---|---|
| Existing sources | still accepted, stored, and readable on the devices that could read them |
| Local model, embeddings, transcripts, cloud, external tools | stopped until you declare the addresses and approve them |
| New sources and newly paired devices | nothing until you approve them |

The assistant's own records are two more sources: `mac:gateway` for conversations and `secretary` for reminders and remembered facts. A model needs `analyze` for both to answer in the App. If it runs on another machine, it also needs `disclose` for both.

Upgrade the App, the collectors, and the server together. A file must now name its source: the header `Local-Helper-Source` on port 8090, the field `source` from the App. If one side is older, records without files still arrive, and nothing is lost:

| Older side | What happens until it is upgraded |
|---|---|
| Collector | uploading a file gives `422`. The bookmark stays before it, and the upgraded collector continues there. A collector that does not know `denied` takes a withheld bookmark for a first run, but its batch with a new bookmark is refused, so the saved one is not lost |
| App | uploading a recording gives `426`. The recording waits on the phone |
| Server | it answers `400` to the new App. The recording waits on the phone |

### Going back to the older version

Older code does not know these tables. On an upgraded database it runs without checking any permission, so a source you have denied can be read again. To go back, restore the backup from before the upgrade together with the older version. Decisions and data recorded since then are not in that backup. The App has already deleted from its outbox what the Mac had accepted.

### After restoring a backup

Restore the complete dump of the database. A dump of the schema `public` alone lacks the views that apply the decisions, in `public_visible`, and every read then fails. The [backup inventory](backup-inventory.md) lists what a backup must hold.

The backup holds the decisions as they were when it was made. A permission you withdrew later is open again, and an address may now lead somewhere else, above all on another Mac. A backup from before this version has no decisions: `local-helper migrate` then keeps every source readable where it was readable before.

Before you start any service, close everything:

```bash
local-helper permission deny '*' access '*'
```

```bash
local-helper permission deny '*' analyze '*'
```

```bash
local-helper permission deny '*' disclose '*'
```

Compare `local-helper permission list` with what you want today. Enter the changes made after the backup, and declare each address again after checking what is behind it. Then open what remains:

```bash
local-helper permission revoke '*' access '*'
```

```bash
local-helper permission revoke '*' analyze '*'
```

```bash
local-helper permission revoke '*' disclose '*'
```

Decisions that name a source or a party apply again as listed. These steps replace an earlier decision for every source and every party (`*` and `*`), so record it again if you want to keep it. If you cannot check something, leave it closed.

## What a refusal looks like

| Where | Result |
|---|---|
| Batch or file upload | `403`, `{"error":"not_authorized","denied":[{"source","activity","party","reason"}]}`. Nothing is stored and the bookmark stays |
| Asking for a bookmark (`/v1/exchange`) | `200`. The source is `null` and listed in `denied` with the reason, whether or not it has data. The other sources are answered. The saved bookmark stays as it is |
| Collectors | the round stops at the refusal or the withheld bookmark, without trying item by item and without starting over. After you approve the source, the next round continues at the same bookmark |
| App | only the refused category waits on the phone, and the App names it. The others are sent |
| File upload, other reasons | no source named: `422`. File too large: `413`. The token may not write: `403` with `detail` instead of `error` |
| `/v1/*` reads | the source is missing from results, counts, and freshness. A single record or file: `404` |
| `/v1/tools` | the source is missing from lists. A direct request: `scope_denied` |
| Background model work | the source is skipped. The worker's note in `/v1/status` says so |
| Asking, no permission for the local model | the turn fails with `access_denied` |
| Asking, no permission for the cloud | answered by the local model. The turn records `stay: disclosure` |
| External tool | `local_only`. Nothing is sent, and the proposal is closed |

## Limits

- A declaration is your statement. The program cannot see what a local port does with the data it receives.
- Refusing `retain` stops new data. It does not delete what is stored. See [erasure](删除.md).
- Changing what may be embedded rebuilds the vector index.
- A collector's `write` token can ask for the bookmark, count, and last times of every source that may be collected and is not closed to its device, also of one that another device delivers. After an approval for `*` and `*` is withdrawn, close a source to a collector by naming the source or the device.
- A `write` token can ask whether a file with a known fingerprint is stored, whatever its source. The question names no source.
- A collector already running keeps the position it was told before the decision. Its next batch with a bookmark is refused.
- The App on port 8091 shows its own conversations, reminders, and memos to every paired device. `access` does not cover that.
- Push notifications are encrypted for the paired iPhone. Apple receives only ciphertext, so no decision covers them.
- Results from external tools connected by the agent host have no source in the ledger, so no decision covers them.
- `./do`, and a host that connects an external MCP server itself, run outside the core. The core decides what their device may read and what `./do` gives to Gemini, but not what else they do with what they have read.
- Notes and reminders written from several sources belong to the source `secretary`. Tracing them back and rebuilding them after a withdrawal is [local-helper issue 33](https://github.com/shabi640/local-helper/issues/33) and [issue 34](https://github.com/shabi640/local-helper/issues/34).

## Check it

```bash
python -m pytest -q tests/test_authorization.py
```

The tests need the isolated database from the [offline verification guide](../README.md#offline-verification). They use synthetic data and fake models only.
