# Local Helper

[中文](README.zh-CN.md) · [5.5 design](docs/5.5.md) · [Run locally](docs/mac.md) · [Acceptance](docs/5.5-验收.md)

Local Helper is a personal archive you operate yourself. It keeps explicitly authorized observations, original files, source and device IDs, timestamps, and the owner's own statements and corrections. Collection starts with no grants.

| Device | Eligible records |
|---|---|
| iPhone | Visits reported by the OS, voice memos recorded by the owner, written notes and corrections |
| Mac | Foreground application intervals, observation gaps, written notes and corrections |
| Windows | Foreground application intervals and observation gaps |

Foreground activity does not identify who operated the device. A visit is a partial observation. Notes can describe people and connections in the owner's words and carry a short reference label. The archive never resolves that label.

The runtime has no assistant, model processing, memory generation, external tools or general import service. It does not copy browsing, shopping or video histories, photo libraries, messages, mail, health data, calendars, Git history or assistant sessions. Previously stored originals and owner corrections remain subject to access controls, revocation and erasure.

## Use and upgrades

- Follow the [setup and upgrade guide](docs/mac.md). Update the server first, check [permissions](docs/authorization.md), then opt in on each device. Desktop observation uses a [separate collector](docs/desktop.md).
- Use the [local API](docs/protocol.md) to fetch records and originals or inspect coverage. Missing observations do not prove inactivity.
- Preview [erasure](docs/删除.md). Check the [backup inventory](docs/backup-inventory.md) and reconcile later deletions and revocations before any restored archive can be used. Never promote a rehearsal copy.
- Synthetic tests do not establish hardware permissions, battery usage, background availability or real six-month coverage.

[Decision](docs/adr/0003-data-only-archive.md) · [Docs](docs/README.md) · [Milestone](https://github.com/shabi640/local-helper/milestone/1) · [Contributing](CONTRIBUTING.md)
