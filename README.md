# local-helper

**English** · [简体中文](README.zh-CN.md)

## Sleep Is All You Need\*

\*Just hit record first.

[Some engineers](https://arxiv.org/pdf/2612.38354#page=2) are putting off features for a month or two, betting the next AI model can build them faster.

Fair enough. You can wait for a better model. **You can’t go back and record today.**

**local-helper gives you a personal memory that outlasts any one AI model.** It saves your screen history, conversations, emails, and voice notes on your Mac. Switch models and the new one can search the same archive, use your saved preferences, and revisit the original records with fresh eyes.

So when you wake up, ask your new model a question.

> “Which ideas did I shelve six months ago because AI couldn’t handle them yet? What can we build now?”

Today’s model can find the idea. **Tomorrow’s might build it.**

**Models are replaceable. Your history is irreplaceable.**

---

## How local-helper stores your data

One ingestion API, one append-only log, and six stores.

```text
iPhone app ─┐                                      ┌─ File archive
Email ──────┼─► Ingestion API ─► Log (records) ────┤
Mac screen ─┤       HTTP                           └─ Projectors ┬─ Time series
Other apps ─┘                                                    ├─ Full-text search
                                                                 ├─ Vector search
                                                                 └─ Events
```

Projectors read the log in order. They can replay it from the beginning to rebuild a store.

## The six stores

| Store | Contents | Implementation |
|---|---|---|
| File archive | Original emails, photos, screenshots, MP4 segments of Mac screen recordings, audio, and the raw bytes of each upload batch | A directory on the Mac, with files named by content hash |
| Log | Every version of each record, with three timestamps, source, device, and content hash | PostgreSQL |
| Time series | Heart rate, steps, location samples, and hourly usage per app | PostgreSQL with optional TimescaleDB, using weekly chunks and compression after 30 days |
| Full-text search | Text records, screen descriptions, hourly and daily summaries, and voice transcripts | PostgreSQL GIN index. The application tokenizes Chinese into single characters and adjacent pairs. |
| Vector search | Embeddings of short text passages for semantic search | PostgreSQL and pgvector with an HNSW index. Ollama runs `qwen3-embedding:0.6b` on the Mac. |
| Events | Structured records with fixed fields, such as flight reservations and orders | PostgreSQL |

The log and the file archive are the sources of truth. You can discard and rebuild the other four stores from the log.

The log is append-only. When you explicitly request [erasure](docs/删除.md) with `local-helper erase`, the system clears the contents of the affected rows and retains the rows themselves. The database rejects other updates, row deletions, and truncation.

## Extending the system

- **Add a data type.** Upload records with a new `kind` without changing the server. Numeric samples enter the time series automatically, and text becomes searchable.
- **Add a store.** Write a projector in `local_helper/projections/` and register it in `registry.py`. It will process existing records from the start of the log.
- **Change the embedding model or vector dimensions.** Update `.env` and restart. The vector projector detects the change, adjusts the schema, and regenerates the embeddings.
- **Change how records are parsed or stored.** Increment the projector version or run `local-helper replay NAME`. The projector clears its own store and replays the log.

Keeping the original uploads lets future tools make use of data you already have.

## Getting started on macOS

Install PostgreSQL, pgvector, and Ollama with Homebrew. The API, projectors, and Screenpipe importer run as launchd services. Follow the [Mac setup guide](docs/mac.md) first. The linked technical guides are in Chinese.

```bash
. .venv/bin/activate
set -a; . ./.env; set +a
mkdir -p data/archive       # Create the file archive on first use
local-helper migrate
local-helper pair-code      # Generate a pairing code for the iPhone collector
local-helper status
```

To collect email, configure your mailbox and token in `.env`, then run `python -m collectors.imap_mail imap`.

### Optional semantic search

Keyword search works without an embedding model. To enable semantic search with Ollama and `qwen3-embedding:0.6b`, add these lines to `.env`.

```bash
LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1
LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:0.6b
```

Run `local-helper embed-check` to test the configuration. The [local embeddings guide](docs/local-embedding.md) covers installation, benchmarks, switching models, and what happens if Ollama stops.

### Connecting the Secretary app

The iPhone and Mac apps use a separate service at `127.0.0.1:8091` with one endpoint, `POST /lh`. Each device signs its requests and encrypts them with the Mac’s public key. The service streams encrypted response chunks back to the device.

The iPhone connects through a Cloudflare Tunnel. The Mac app connects directly. Pairing codes are available through `pair.sock`, a Unix socket restricted to the local user. See the [app protocol](docs/秘书接口.md) and [service guide](docs/秘书后台.md) for startup, commands, configuration, and keys.

```bash
local-helper secretary pair        # Show a QR code for iPhone. On Mac, click Pair in the app.
local-helper secretary devices     # List paired devices. Use revoke dev_… to revoke one.
```

Keep the ingestion API on port `8090` bound to localhost. Leave it out of the tunnel and off the public internet.

## Common commands

| Command | What it does |
|---|---|
| `local-helper migrate` | Create or upgrade the database schema. |
| `local-helper pair-code` | Generate a single-use pairing code. |
| `local-helper token --name NAME --scopes read` | Issue a read token for the assistant or a server-side collector. |
| `local-helper project --watch` | Run the projectors continuously. |
| `local-helper replay NAME` | Clear one projector’s store and rebuild it from the beginning of the log. |
| `local-helper retry screen_descriptions` / `local-helper retry screen_summaries` | Retry failed screen descriptions or hourly and daily summaries up to three times per item. A successful retry clears the error and updates affected summaries and search results. Unresolved errors remain on record. |
| `local-helper retry voice_transcripts` | Retry failed [voice transcriptions](docs/语音转文字.md) on the Mac. |
| `python scripts/names_stats.py` | Estimate false positives in [name matching](docs/语音转文字.md) using the local dictionary and indexed screen text and descriptions. Prints counts only. |
| `local-helper status` | Show when each source last sent data, how far each store has progressed through the log, and what is blocking it. |
| `local-helper embed-check` | Check connectivity, vector dimensions, retrieval accuracy, speed, and estimated backfill time. |
| `local-helper revoke DEVICE_ID` | Revoke a collector or Secretary device. An unknown ID produces an error and lists available devices. |
| `local-helper ask [-c CONVERSATION] QUESTION` | Stream an answer from the [assistant gateway](docs/秘书网关.md). With a cloud key, the gateway pseudonymizes the request locally before sending it. Without a key, a local model answers. Requires the `chat` scope. |
| `local-helper preview [-c CONVERSATION] QUESTION` | Show the full outgoing cloud request without sending or logging it. |
| `local-helper turns [-c CONVERSATION]` | Review gateway history, including outgoing requests, blocked content, answers, and timings. |
| `local-helper secretary pair` | Display a single-use iPhone pairing QR code and its text equivalent. It expires in 15 minutes. The Mac app can also display it in Settings. |
| `local-helper secretary devices` / `local-helper secretary revoke dev_…` | List or revoke paired Secretary devices. |
| `local-helper secretary reset-keys` | Rotate all service keys. Every device must pair again. |
| `local-helper secretary push-test` | Send a test push notification to all paired iPhones. |
| `local-helper secretary remind --in 10m TEXT` | Schedule a reminder in ten minutes. The service sends a message and a push notification when it is due. |
| `local-helper erase range --from … --to … [--source SOURCE] [--app APP]` | Erase a time range, optionally filtered by source or app. This covers log contents, files, MP4 frames, search results, summaries, and Screenpipe data. The rule also applies to records that arrive later. The default is a dry run. Add `--execute` to [erase data](docs/删除.md). |
| `local-helper erase conversation --app APP --title TITLE` / `--id ID` | Erase a conversation captured on screen or a Secretary conversation by ID. The permanent Secretary thread is cleared in place. Add `--turns` to erase exchanges that cited the deleted material and subsequent turns in those conversations. |
| `local-helper erase rules [--execute]` | Run the image-only deletion rules in `docs/删除规则.md` on demand. The background projector also runs them daily. |
| `python -m collectors.imap_mail dir DIRECTORY` | Import a directory of `.eml` files. |

See the [upload protocol](docs/protocol.md) for record formats and fields for each data type.

## Local development and testing

Use PostgreSQL with pgvector. The tests clear the test database, so use a dedicated database and role as described in step 3 of the [Mac setup guide](docs/mac.md).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export LOCAL_HELPER_TEST_DSN=postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_test
python tests/testdb.py create local_helper_test      # Also creates the test role
python -m pytest -q
```

## Validation results

### Linux

On a four-core Linux host running PostgreSQL 16.15 and pgvector 0.6.0, all 31 tests passed against the actual HTTP API and database. The API, projectors, and email collector also ran together as three separate processes.

An Ollama-compatible test service ran in a separate process with a 4,096-dimensional `/v1/embeddings` endpoint. Tests covered upgrading an existing database, creating a 1,024-dimensional store, searching, and falling back to keyword search when the service stopped. The projector retried after 5, 10, and 20 seconds and caught up automatically once the service returned.

Benchmarks from `scripts/bench.py` used a regular PostgreSQL table for time series.

| Operation | Time |
|---|---|
| Ingest 535,408 records, including 604,800 location samples in 1,008 records | 32.5 s |
| Process all records with three projectors, producing 1,148,000 samples and 20,000 searchable documents | 47.1 s |
| Compute hourly averages across 500,000 heart rate samples | 76 ms |
| Retrieve one day of raw heart rate data (17,280 samples) | 21 ms |
| Retrieve one hour of location data at one sample per second (3,600 samples) | 28 ms |
| Search 20,000 documents for two terms | 22 ms |
| Look up a record by exact ID | 3 ms |

### macOS

The December 8, 2026 setup used an M4 Mac with 16 GB of RAM, PostgreSQL 18.7, pgvector 1.0.0, and Python 3.13.18. All 453 tests passed on December 9. The API and projectors ran under launchd.

- **Screen capture.** Every 30 seconds, the importer copied Screenpipe frames, compressed MP4 segments, UI elements, UI events, and messages parsed from Claude windows into the log. Screen text and messages were searchable. The endpoint `/v1/frames/{seq}/image` retrieved individual frames from MP4 segments. Screenpipe retained seven days of data. Run `python -m collectors.screenpipe check` to reconcile each table.
- **Screen descriptions.** Qwen ran on a Windows host and generated one description per screen segment. The host prioritized local-helper, loaded the configured model when necessary, and kept it loaded afterward. On December 8, processing 41 segments took 5 minutes and 13 seconds, including 68 seconds of model loading. See [screen capture](docs/screen-capture.md).
- **Hourly and daily summaries.** Starting December 9, the same model and worker thread generated summaries using local time. Results appeared in `/v1/summaries`, search, assistant tools, and daily journals at `docs/总结/YYYY-MM-DD.md`. Summaries also covered hours with only voice memos. They labeled dictated text, and the journal listed recording times and durations. After changing a summary prompt, run `scripts/summary_eval.py` with Qwen. It tests synthetic examples with screen activity, voice memos, and both together. See [screen summaries](docs/screen-capture.md).
- **Personal assistant.** Qwen Code answered “What did I look at on my computer in the last hour?” using five read-only tools from `local_helper/mcp_server.py`. Only Qwen Code used the configuration in `qwen-mcp.json`. See the [assistant guide](docs/秘书.md).
- **Assistant gateway.** The gateway retrieves records locally. Qwen selects and rewrites relevant material and identifies entities. The gateway replaces names with aliases, checks the outgoing request, restores names as the cloud response streams in, and logs each turn. The API exposes `POST /v1/gateway/ask` and `GET /v1/gateway/turns`. The CLI offers `local-helper ask` and `local-helper preview`. The December 9 review added normalization, folded matching, regular expressions, Gitleaks rules, URL handling, and name restoration outside links only. Tests covered the implementation. A local run with real data stopped before sending because a cloud key was still pending. See the [gateway guide](docs/秘书网关.md).
- **Secretary app service.** The launchd service `local-helper.secretary` ran at `127.0.0.1:8091`. The encryption layer passed the Appendix A examples from RFC 9458 and draft 08 of Chunked OHTTP, plus test vectors generated in Python and Swift. The reference client completed pairing, the hello exchange, and synchronization. Responses stayed local without a cloud key. Push tests used a mock APNs service pending a `.p8` key. The tunnel was still unconfigured. See the [service guide](docs/秘书后台.md).
- **Speech recognition.** On December 9, the Mac ran sherpa-onnx 2.0.3, Qwen3-ASR-0.6B int8, and Silero VAD locally. One minute of synthetic audio took 6–7 seconds to transcribe, with 2–3 GB peak memory and a 1.1% Chinese character error rate. The production database had no voice memos yet because installation on a physical device was pending. See [speech recognition](docs/语音转文字.md).
- **Embeddings.** Ollama 0.40.21 ran `qwen3-embedding:0.6b` with 1,024 dimensions. It passed all four `embed-check` cases and processed about 4,700 characters per second. See [local embeddings](docs/local-embedding.md).

### What these runs did not cover

- TimescaleDB chunking and compression on either host. TimescaleDB was unavailable on the Linux machine. Function signatures were checked against the 2.32.1 source.
- IMAP collection from a real mailbox. Tests used a simulated mailbox to check retrieval and resumption.
- The OpenAI embeddings API.

## Next steps

1. Add image deletion rules to the [Mac screen capture pipeline](docs/screen-capture.md). Screenpipe and the importer already run continuously, index screen segments, retain images as MP4 segments, and produce descriptions and hourly and daily summaries.
2. Implement the iPhone outbox and uploads following the [upload protocol](docs/protocol.md).
3. Add separate projectors for KItinerary and model-based extraction to write structured records to the `events` table.
