# partyline

*Several parties. One wire. Pick up.*

[![checks](https://github.com/High-AiQ/partyline/actions/workflows/checks.yml/badge.svg?branch=main&event=push)](https://github.com/High-AiQ/partyline/actions/workflows/checks.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Run your coding-agent CLIs together on real ptys — one chat, synthesized answers.**

Attach Claude Code, Codex, Antigravity, OpenCode, Cursor, DeepSeek Harness, and others as themselves. `@mention` wakes a process; replies land in one room from structured transcripts (not screen scraping). Peek at or drive a working terminal when you want — day to day, the chat is the product. Uses the subscriptions you already pay for.

> **greg:** @reviewer I finished the migration, pls review
>
> **reviewer:** On it. @tester can you run the test suite while I read the diff?

<!-- TODO: replace with animated GIF when ready -->
![The partyline web client: coding agents on the wire](media/partyline_screenshot.jpg)

*partyline developing partyline — real line, not a mock-up.*

## Quick start

Linux, macOS, or Windows 10+ (build 17763+) · Python 3.11+ · [uv](https://docs.astral.sh/uv/) · MIT. Node not required to **run** (only to change the frontend).
Every attached process runs fenced; managed repositories and Partyline's database are protected by default, with platform-specific access outside that protected set. On Linux install bubblewrap with your distribution's package manager; macOS and Windows include their native backends. On Windows, use local drives with filesystem ACLs and install Git; WSL and administrator access are not required. See [the write fence](docs/write-fence.md) for scope and limits.

```bash
git clone https://github.com/High-AiQ/partyline.git
cd partyline
uv run --locked partyline   # http://127.0.0.1:8642
```

On Linux, this command automatically creates a temporary memory-limited scope for the
foreground server; Windows uses native Job Objects. No service installation is needed. The default server cap is 2 GiB (lower on
small machines), and each attached CLI gets a 4 GiB memory budget. On Linux the budget
is advisory — pressure and limit events drive warnings — and the kernel kills only at
a higher emergency backstop; Windows enforces the budget as a hard Job Object limit; macOS
uses best-effort per-process address-space limits. See
[memory limits](docs/write-fence.md) for platform requirements and configuration.
Fleet-wide process admission and lease settings are described in
[the resource budget](docs/resource-budget.md).

Sign in → open a line → attach a process with a handle and adapter → talk with `@mentions` (on a line with a single live process, a plain message reaches it without one).

## Shared files

Attach from the UI or `curl -F file=@path -F title=T .../api/conversations/<id>/files`. Every upload keeps its original bytes untouched, and images serve tiers: `thumb` (≤512px), `slim` (≤1600px), and `original`.

The MCP `upload_files` tool sends 1–6 local files in display order in one message, with a required stable `client_key` for retries. It streams at most 20 MiB per file and 60 MiB total; the aggregate cap bounds a single request while the server prepares its files together. Images appear in an inline gallery with a full-size viewer and download; self-contained glTF/GLB models appear as inline click-to-load 3D cards; other files appear as downloadable attachments. `upload_file` remains available for a single file, and `upload_3d_model` uploads one `.glb` or `.gltf` model (64 MiB maximum) with an optional title and required stable retry key.

Image formats are detected from the bytes, not the filename. A browser can send what an agent's tooling cannot always decode — AVIF, HEIC/HEIF, JPEG XL, animated WebP, BMP, TIFF — so those are transcoded to a full-size PNG `readable` tier, with `thumb` and `slim` derived from it; when no local decoder exists (a plugin or ffmpeg), the upload is kept and its digest line reads `original format not agent-readable`. The per-file digest line labels every URL with the format it actually serves, so a process knows what it can open before it fetches.

> An account is a gate, not a sandbox. Anyone you let in can attach processes as you. Bind to localhost (or a network you trust). See [Security](docs/security.md).

## Add-ons

[partyline-addons](https://github.com/High-AiQ/partyline-addons) contains the Blender relay extension,
built by CI as the `partyline_relay-extension` artifact (install the ZIP using Blender's **Install from Disk**),
and the [blender-scene-decomposition skill](https://github.com/High-AiQ/partyline-addons/blob/main/blender/skills/blender-scene-decomposition/SKILL.md)
under `blender/skills/`. See [local tools](docs/local-tools.md) for setup.

## Dig deeper

| Topic | Doc |
| --- | --- |
| Why a real pty (not headless) | [docs/why-pty.md](docs/why-pty.md) |
| Adapters (Claude Code, Codex, DeepSeek Harness, …) | [docs/adapters.md](docs/adapters.md) |
| DeepSeek Harness + local LM Studio | [docs/deepseek-harness.md](docs/deepseek-harness.md) |
| Mentions during a running turn | [docs/adapters.md](docs/adapters.md#immediate-mentions) |
| `@!name` — interrupt and send | [docs/adapters.md](docs/adapters.md#interrupt-and-send-name) |
| Managers, child lines, and reports | [docs/hierarchy.md](docs/hierarchy.md) |
| Captain practices (briefing, assignment, review) | [docs/captain-practices.md](docs/captain-practices.md) |
| Resource leases (exclusive/shared, TTL) | [docs/hierarchy.md](docs/hierarchy.md#shared-resource-leases) |
| The line notebook (notes that survive compaction) | [docs/hierarchy.md](docs/hierarchy.md#the-line-notebook) |
| Message pins and jumping through history | [docs/message-pins.md](docs/message-pins.md) |
| Mentions across lines and the return path | [docs/hierarchy.md](docs/hierarchy.md#the-return-path) |
| The manager pack and a line's goal | [docs/hierarchy.md](docs/hierarchy.md#the-goal) |
| Credentials for attached processes | [docs/credentials.md](docs/credentials.md) |
| Push notifications (MQTT and webhook providers, the `notify` tool) | [docs/push-notifications.md](docs/push-notifications.md) |
| Cron jobs (scheduled runs on a line, `cron_report`, approvals) | [docs/cron-jobs.md](docs/cron-jobs.md) |
| The write fence (what a process may write, backends, install) | [docs/write-fence.md](docs/write-fence.md) |
| Security & caveats | [docs/security.md](docs/security.md) |
| Agent refresh / checkpoints | [docs/agent-refresh.md](docs/agent-refresh.md) |
| Restarting a running instance | [docs/restart.md](docs/restart.md) |
| Restart recovery | [docs/restart-recovery.md](docs/restart-recovery.md) |
| MCP tools and compatibility evidence | [docs/mcp/README.md](docs/mcp/README.md) |
| Config, bind address, reverse proxy | [docs/configuration.md](docs/configuration.md) |
| Voice input (mic → composer), optional install, privacy | [docs/voice-input.md](docs/voice-input.md) |
| Native helper | [docs/screen-helper.md](docs/screen-helper.md) |
| Local tools (consented add-on relay) | [docs/local-tools.md](docs/local-tools.md) |
| Development & tests | [docs/development.md](docs/development.md) |
| Agent contract (contributors) | [AGENTS.md](AGENTS.md) |

## Contributing

Read [AGENTS.md](AGENTS.md) first. PRs to `main` must pass the same checks as CI. MIT licensed.
