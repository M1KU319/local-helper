# Local Helper

**English** · [简体中文](README.zh-CN.md) · [Documentation](docs/README.md) · [Contributing](CONTRIBUTING.md)

**Models are replaceable. Your history is irreplaceable.** Local Helper keeps an archive of the screen activity, email, voice notes and phone records you choose to collect. A different agent can search the same evidence and use preferences you have confirmed.

> Why did I set that idea aside six months ago? Which of the obstacles can we solve today?

To answer that question, an agent needs access to the original material, the opinions people expressed at the time and the outcomes that can be verified. The setup instructions below describe the Stage 5 interfaces tested offline.

## Stage 5.5 plan · Multi-source personal memory

[Milestone](https://github.com/shabi640/local-helper/milestone/1) · [Design](docs/5.5.md) · [Epic index](docs/待办.md) · [Architecture decision](docs/adr/0001-memory-boundary.md) · [Acceptance criteria](docs/5.5-验收.md)

The plan covers Codex sessions, local Git history, one primary browser and Apple Notes. It adds coverage reporting, authorized historical reads, restore drills, cross-source event linking and evidence-backed journals to the roadmap. Check each issue for delivery and verification status.

Collectors read and resume sources. The core stores original records, versions and permissions and serves queries. Optional background components organize events and propose derived memories. Agents decide how to respond and follow up. [GitHub Issues](https://github.com/shabi640/local-helper/issues) tracks development work.

## What runs where

Start with [one read-only reminder query](#quick-start-on-macos). It exercises the database, the local service and a client without a model, a paired phone or an external account. For the original motivation, see [the project introduction](docs/项目简介.md).

```text
Collectors → ingestion API → records + archived bytes → projections
                                  ↑                       ↓
Script / App ──────────→ local-helper services ← search, events, sync
                                  ↑
Agent ─┬─ local-helper MCP ───────┘
       ├─ external MCP / SDK ── remote services
       └─ host tools ────────── browser, other native tools
```

| Component | What it does |
|---|---|
| Personal archive | Collectors submit versioned data through the [ingestion protocol](docs/protocol.md). PostgreSQL holds the journal, device, source, times and hashes. Content-addressed storage holds original batches and media. Keep both when backing up. |
| Projections | Workers read the journal in sequence. They build time series, full-text indexes, optional vectors and structured events. Check the projection checkpoint before interpreting an empty result. |
| Local service | Preserves grants, privacy restrictions, versions, transactions, receipts and recovery. A Python script, an MCP client and the App can use the same local operations. |
| Built-in Agent | A small replaceable loop can answer, clarify, request an authorized operation, inspect evidence, wait or finish. The signed App uses it by default. An independent client can skip it entirely. |
| Other providers | The Agent or host connects directly to external MCP services, an SDK or a browser. Those providers have separate permissions. A local tool token gives no access to Gmail, the desktop, a terminal or an arbitrary file. |

The journal is append-only except for explicit [erasure](docs/删除.md). Rebuild a derived store with `local-helper replay NAME` after checking the projector and its inputs. Full-text search uses a PostgreSQL GIN index. Vector queries on the tool service require a compatible vector supplied by the caller. [Embedding](docs/local-embedding.md), [screen capture](docs/screen-capture.md) and [transcription](docs/语音转文字.md) are optional and have their own setup and resource requirements.

## Quick start on macOS

Use a fresh checkout and a new database for this walkthrough. The package requires Python 3.11 or newer. The offline check used Python 3.13, PostgreSQL 18 and pgvector. The database needs the `vector` extension even if you never compute an embedding. TimescaleDB is optional. If it is installed on the server, have the administrator prepare that extension too.

### 1. Prepare an empty database

On a new Homebrew installation, run these **once** as the local database administrator. If PostgreSQL is already running, use its matching pgvector build and port. Skip database creation for upgrades.

```bash
brew install python@3.13 postgresql@18 pgvector
brew services start postgresql@18
export PATH="$(brew --prefix postgresql@18)/bin:$PATH"
createuser -P --no-superuser --no-createdb --no-createrole local_helper
createdb -O local_helper local_helper
psql -d local_helper -v ON_ERROR_STOP=1 \
  -c 'REVOKE CONNECT ON DATABASE local_helper FROM PUBLIC' \
  -c 'CREATE EXTENSION IF NOT EXISTS vector'
```

Keep the password outside the repository. For example, use a private libpq passfile (`~/.pgpass`, mode `0600`) with a matching host, port, database and role. Use the dedicated owner for migrations and the service.

### 2. Start just the local tools

From the checkout root, run the following in one terminal. The last process stays in the foreground.

```bash
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
export LOCAL_HELPER_DSN='postgresql://local_helper@127.0.0.1:5432/local_helper'
export LOCAL_HELPER_BLOB_DIR="$PWD/data/archive"
mkdir -p "$LOCAL_HELPER_BLOB_DIR"
local-helper migrate
python -m uvicorn --factory local_helper.api:create_tools_app --host 127.0.0.1 --port 8097
```

This starts the loopback `/v1/tools` service. It does not run collectors, background projections, chat or inference. Use explicit environment variables for these commands. If using a private `.env`, load it through your process manager or `python -m dotenv -f .env run -- …`. Keep archive, memory and key paths private. Use absolute paths when switching worktrees.

### 3. Grant access on the trusted host and make a call

In a second terminal at the same root, activate `.venv` and export the same `LOCAL_HELPER_DSN`. The following **administrator** example creates a device and gives its token access to `reminders.list` for ten minutes. Reminders belong to the source `secretary`, so the device also needs `access` to that source. It stores the token in the shell without printing it to the terminal.

```bash
LOCAL_HELPER_TOOL_TOKEN="$(python - <<'PY'
import os
import psycopg
from psycopg.rows import dict_row
from local_helper import auth, authorization, operations

with psycopg.connect(os.environ["LOCAL_HELPER_DSN"], row_factory=dict_row) as conn:
    device = auth.create_device(conn, "reminder-reader", "server")
    token = auth.create_token(conn, device, ["tools:read"])
    authorization.decide(conn, "secretary", "access", device, "allow")
    operations.grant(conn, token, tools=["reminders.list"], local_only=True, seconds=600)
print(token)
PY
)"
export LOCAL_HELPER_TOOL_TOKEN
export LOCAL_HELPER_TOOL_URL=http://127.0.0.1:8097
./do --tools list
printf '%s\n' '{}' | ./do --tools call reminders.list
```

Expect the list to include `reminders.list` and the call to return `state=confirmed` with an empty page on a new database. The CLI uses the tool arguments directly on stdin. To inspect fields, run `./do --tools describe reminders.list`. Give a trusted client only its tool URL and short-lived token. Never give an Agent database credentials or the grant script.

<details>
<summary>Use a Python client in place of the CLI</summary>

```python
import os
from local_helper.tool_client import Client

c = Client(os.environ["LOCAL_HELPER_TOOL_URL"], os.environ["LOCAL_HELPER_TOOL_TOKEN"])
try:
    print([t["name"] for t in c.list_tools()])
    result = c.call("reminders.list", {})
    print(result.state, result.code, result.operation_id)
finally:
    c.close()
```

</details>

## Connect an MCP client

Configure the client to start the virtual environment’s Python over stdio with the following command. Pass `LOCAL_HELPER_TOOL_URL` and `LOCAL_HELPER_TOOL_TOKEN` privately. The HTTP service must be running.

```bash
python -m local_helper.mcp_server --tools
```

Here is a complete example using the installed MCP SDK. It prints the available names and the receipt state.

```python
import os
import sys
import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

async def main():
    spec = StdioServerParameters(
        command=sys.executable,
        args=["-m", "local_helper.mcp_server", "--tools"],
        env={k: os.environ[k] for k in ("LOCAL_HELPER_TOOL_URL", "LOCAL_HELPER_TOOL_TOKEN")},
    )
    async with Client(spec) as peer:
        print([t.name for t in (await peer.list_tools()).tools])
        reply = await peer.call_tool("reminders.list", {"args": {}})
        print(reply.structured_content["state"])

anyio.run(main)
```

### What can a caller discover?

The service offers up to **18 built-in tools** and **6 optional local mail tools**. Discovery reflects the host configuration and grant. Use `tool.describe` with `{"name":"reminders.create"}` for a granted tool’s full contract. The MCP server also publishes `operation.status`, `operation.result` and `operation.cancel` for the caller’s own operations.

| Domain | Local tools |
|---|---|
| Archive and indexes | `records.sources`, `records.list`, `records.search`, `records.read`, `files.read` for attached bytes only |
| Calendar and progress | `calendar.events` for local events, `sync.status`, `sync.coverage` for what was read and what is missing, `jobs.status` |
| Reminders | `reminders.list`, `reminders.create`, `reminders.move`, `reminders.rename`, `reminders.skip`, `reminders.cancel` |
| Memory and preferences | `memory.list`, `memory.write`, `memory.forget` subject to protected entries and privacy rules |
| Already collected mail | `mail.accounts`, `mail.search`, `mail.read`, `mail.thread`, `mail.attachments`, `mail.attachment` require a host-provided account mapping |

Use a returned cursor with the original filters. Read current IDs and versions before edits. Memory operations use `LOCAL_HELPER_ABOUT_ME` and `LOCAL_HELPER_HABITS` for file synchronization. Local mail reads archived originals. An independent `gmail.*` provider can query a live account only when separately configured and authorized.

### Explicit writes and uncertain results

A trusted administrator can issue a **different** token by changing the example above to `["tools:read", "tools:write"]` and `tools=["reminders.list", "reminders.create"]`. Restrict targets where applicable. Use a disposable database to try the following MCP arguments for `reminders.create`. It **creates a reminder**. Use a fresh UUID for each new effect and a future time.

```json
{"args":{"text":"Check the draft","schedule":{"at":"2042-05-10T09:00:00","zone":"UTC"}},"operation_id":"9dfde05b-9fd6-4b91-89da-786ed500bdce"}
```

For `operation.status` or `operation.result`, pass the same identifier.

```json
{"operation_id":"9dfde05b-9fd6-4b91-89da-786ed500bdce"}
```

A timeout must be greater than zero and at most 1,800 seconds. A rejected request includes the offending fields when available. For `unknown` or `dispatched`, check that same operation before deciding what to do. An observed click does not establish business acceptance. A lost response never justifies a new submission on its own. Cancellation cannot undo an already committed change. Clear the temporary token with `unset LOCAL_HELPER_TOOL_TOKEN` when done.

## Collect data, use the existing reader or pair the App

**Ingestion and projections.** In a configured environment, run these in separate processes. The full API also hosts local tools, so you can point `LOCAL_HELPER_TOOL_URL` at it instead of starting a second tool service. Projections may use configured models. Enable only the collectors and permissions you intend to use.

```bash
python -m uvicorn --factory local_helper.api:create_app --host 127.0.0.1 --port 8090
local-helper project --watch
```

**Permissions.** Nothing is accepted, analyzed, shown or sent until you allow it per source. This accepts and keeps one source and lets every device read it. For models, declare their address first. See [authorization](docs/authorization.md).

```bash
local-helper permission allow iphone:notes collect
local-helper permission allow iphone:notes retain
local-helper permission allow iphone:notes access '*'
```

**Existing read-only MCP.** The original reader uses the full API. If needed, run this once on the trusted host.

```bash
local-helper token --name local-reader --scopes read
```

Save just the displayed token as `LOCAL_HELPER_READ_TOKEN` in the client’s private environment. Then launch the reader over stdio.

```bash
export LOCAL_HELPER_URL=http://127.0.0.1:8090
python -m local_helper.mcp_server
```

This mode exposes seven reads including search, record lookup and screen summaries. It acquires no write permissions. To give a client a narrower list, use the explicit grants above.

**Signed App.** Follow the [App setup](docs/秘书App.md), [signed protocol](docs/秘书接口.md), [backend guide](docs/秘书后台.md) and [model interface](docs/模型接口.md). Configure the reachable `LOCAL_HELPER_SECRETARY_URL`, private keys directory and a compatible local inference service for chat. Only one signed entrance can own a database. Start the first command in its own terminal and run the pairing and device commands on the trusted host.

```bash
python -m uvicorn --factory local_helper.secretary.server:create_app --host 127.0.0.1 --port 8091
local-helper secretary pair
local-helper secretary devices
```

The App uses signed `/lh` requests. A paired device is distinct from a tool token. The default entrance retains local secretary actions. For additional capabilities a trusted host binds the device, scoped grant and configured providers through `Services.bind`. The Agent can combine local reads with a separately authorized SDK or browser. `./do URL …` uses an interactive host with its own browser setup. `./do --tools` talks only to the local tool API. There is no desktop control service. See [wiring and limitations](docs/秘书五阶段收尾.md).

## Upgrading an existing installation

1. Identify the current commit and settings. Back up PostgreSQL, archived bytes, memory files, keys and settings together. Preserve local edits. Test the upgrade against an isolated copy first.
2. In a maintenance window, stop writers, update to `main`, activate the intended virtual environment and run `python -m pip install -e .`. Keep the original database and absolute storage paths. Run `local-helper migrate` once with those settings. The upgrade check from `f95a2a87` applied migrations 034 and 035 and preserved the synthetic record. Migration 036 keeps existing sources collected, stored and readable. Models and the cloud stop until you [declare and approve them](docs/authorization.md#upgrading).
3. Start only the services you need. Check projection progress, device pairing, existing reminders and grants before resuming collection. Register external providers with the Agent host. The local API no longer accepts a general adapter list. A Git update alone does not migrate the database, reinstall the App or restart processes.

## Troubleshooting

- **No tool or `scope_denied`.** Check the selected MCP mode, device, scope, tool list, target and expiry. An unconfigured provider stays unavailable.
- **`403 not_authorized`, or a source is missing.** Run `local-helper permission list`. See [authorization](docs/authorization.md).
- **No search results.** Check the source and time window, then `sync.status`. Run the appropriate collector and projector. A live mailbox and a local snapshot can differ.
- **Stale version or page.** Read the changed object again. Restart pagination with the same filters if its cursor expired.
- **No model configured.** Use the standalone tool service for deterministic calls. Chat and model-backed jobs need separate configuration.

## Offline verification

Use a clean export, isolated home and a dedicated local PostgreSQL test cluster with pgvector. The example assumes a local administrator can create the marked database and a test-only role. Configure libpq for this isolated cluster. **Tests clear their test database.** Never point them at an installation with personal records.

```bash
python -m pip install -e '.[dev]'
export LOCAL_HELPER_TEST_DSN='postgresql://local_helper_test@127.0.0.1:5432/local_helper_test_docs'
python tests/testdb.py create local_helper_test_docs
python -m pytest -q tests/test_close_mcp.py tests/test_close_pure.py tests/test_close_independent.py
python scripts/check_boundaries.py --review --guards
```

The [closing report](docs/秘书五阶段收尾.md) and [test inventory](evaluation/stage5-close.json) record the exact scope and versions. The tests ran a real MCP client and server, HTTP, signed requests and PostgreSQL with synthetic data. They used controlled substitutes for inference, Gmail and browser interactions. They do not measure model quality or demonstrate a production rollout. Earlier measurements remain in [the historical evaluation notes](evaluation/README.md).
