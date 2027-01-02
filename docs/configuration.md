# Configuration

## Serving on a specific IP or port

The default bind is `127.0.0.1:8642`. To choose another address or port, use command-line
options:

```bash
uv run --locked partyline --host 192.168.1.20 --port 9000
```

You can set the same values with `PARTYLINE_HOST` and `PARTYLINE_PORT`:

```bash
PARTYLINE_HOST=192.168.1.20 PARTYLINE_PORT=9000 uv run --locked partyline
```

For a persistent setting, create `partyline.toml` in the current directory, or
`~/.config/partyline/config.toml`:

```toml
[server]
host = "192.168.1.20"
port = 9000
```

Pass a different file with `--config /path/to/partyline.toml`. Settings are resolved independently
in this order: command-line option, environment variable, config file, then the defaults above.
Values loaded from the local `.env` file are part of the environment layer, so they take precedence
over the TOML config (an explicitly exported environment variable still wins over `.env`).
Binding to a non-loopback address exposes the chat and its ability to start processes to that
network; keep the server on a trusted network. Process-control endpoints such as shutdown remain
restricted to loopback callers — endpoints that *start or stop* a process, not every endpoint
about one. Forgetting an already-stopped card is authorized by capability alone, so an
operator can do it from a LAN browser. Partyline itself speaks HTTP; put TLS on a reverse proxy if you
need it.

When several Partyline servers are reachable from the same browser, give each one a visible,
deployment-neutral label with `--instance-name`, `PARTYLINE_INSTANCE_NAME`, or an `[instance]`
table in the same config file:

```toml
[instance]
name = "Development"
```

The label appears in a compact banner above the line. It does not change storage, networking, or
authentication, and an unset label leaves the existing interface unchanged.

Each running server owns one SQLite file (`PARTYLINE_DB`, default `~/.partyline.db`). Do not
point two processes at the same file: live posts only broadcast inside the process that wrote
them.

## Behind a reverse proxy

partyline builds the absolute URLs it hands to processes from the incoming request, so a proxy
that terminates TLS has to be trusted before the scheme is believed. Uvicorn honours
`X-Forwarded-Proto` only from addresses named in `PARTYLINE_FORWARDED_ALLOW_IPS`, which defaults
to the loopback alone — correct for a proxy on this host, silently wrong for one anywhere else.
Set it to the proxy's address:

```bash
PARTYLINE_FORWARDED_ALLOW_IPS=192.168.1.10 uv run --locked partyline
```

Leave it unset and every media URL goes out as `http://`, the proxy answers `301`, and any
reader that does not follow redirects saves the redirect body instead of the file. Whatever is
trusted here can also lie about the scheme and the client address, so name addresses rather
than widening it to everything.

Files live on disk, segregated by line, under a media root: `PARTYLINE_MEDIA_DIR` when set,
otherwise a `media/` directory named after the database file (`~/.partyline.db` →
`~/.partyline/media/<line>/`). Point it at a NAS mount if the files should live with the
rest of your data. Deleting a line from the sidebar, or purging an archived one, deletes its files too — only files owned by that line; media another line forwarded or shared into its own folder stays. Every media response is `nosniff`.
Only `image/*` (except SVG), `audio/*`, `video/*`, `application/pdf`, and `text/plain` are
served `inline`; everything else — including HTML, XHTML, SVG, and XML — is
`Content-Disposition: attachment`, so user documents are never executed from partyline's origin.

## Feature flags

A flag is a named boolean with a registered default in `partyline/features.py`; the registry
is the complete list, and a name outside it is refused at startup rather than silently
enabling nothing. Resolution is environment over config file over default — the same layers as
the bind address, minus a command-line option, because a flag is a deployment decision written
down rather than a run's mood. `GET /api/features` reports what the server runs with.

```toml
[features]
heartbeat = true   # off by default since 1.23.0
```

| flag | default | status | what it switches |
|---|---|---|---|
| `heartbeat` | off | deprecated | the root captain's self-timer (`/api/heartbeat`, the scheduler, and the pack paragraph that teaches it). The return path and goal riders made a tree ring its captain on every event that matters, so the timer stopped earning its wake-ups. Off means the routes answer 404 with the way to switch it on and nothing ticks; the code stays whole in case a fleet shows a gap. |

## Environment and config file

Partyline measures delay on real traffic and never samples an idle loop. Each HTTP request
(until its response starts), every websocket send (chat events from the moment they were handed
over, terminal output from its enqueue, screen and local-tool messages from the call; a send that
then fails is still counted), and every call an adapter makes back into the runtime (speech,
status, session id, compaction, resume backlog, delivery credit; wrapped once in the base
adapter, so every adapter is covered) is timed with a monotonic clock. One that takes
longer than `PARTYLINE_SLOW_OP_THRESHOLD` seconds (default 0.25) logs
`slow operation <name> took N ms`, at most once per name per `PARTYLINE_SLOW_OP_COOLDOWN`
seconds (default 10). The check runs when the operation ends, so no timer exists. Names are
the route template (`POST /api/hooks/{att_id}/{token}`), `push <event type>`,
`push terminal`, `push screen`, `push chat` or `dispatch <adapter> <callback>`; they never contain
request URLs, tokens, queries or message contents. The duration is wall time and includes awaited I/O, so a slow name says
where to look, not that the loop was blocked. A loop that never returns logs nothing until it
does; send `SIGUSR1` to the server process (`kill -USR1 <pid>`) to print every thread's stack
(code locations only) to its stderr. The sampling interval and watchdog settings of the
earlier probe no longer exist.

| env var | default | notes |
|---|---|---|
| `PARTYLINE_PORT` | `8642` | bind setting; see [Serving on a specific IP or port](#serving-on-a-specific-ip-or-port) |
| `PARTYLINE_HOST` | `127.0.0.1` | bind setting; see [Serving on a specific IP or port](#serving-on-a-specific-ip-or-port) and [Security](security.md) |
| `PARTYLINE_INSTANCE_NAME` | unset | optional label shown above every line; CLI/config precedence matches bind settings |
| `PARTYLINE_DB` | `~/.partyline.db` | conversations, messages, attachments. One file per running server — do not share it across processes |
| `PARTYLINE_PRESETS_FILE` | beside the database | [Attach presets](presets.md) in TOML, reloaded on read |
| `PARTYLINE_PROCESS_MEMORY_LIMIT` | `4G` | Default per-process memory budget. On Linux it is advisory (warnings), and each attached process's transient systemd scope gets `MemoryMax` at the emergency backstop above it — 1.5× or +1 GiB, within 3/4 of host RAM — verified before the CLI starts. Windows enforces it as a hard Job Object limit |
| `PARTYLINE_SERVER_MEMORY_LIMIT` | `2G`, or 5/8 of RAM if smaller | Cap for the automatically created Linux foreground server scope; must be positive and below host RAM. Installed services retain their unit's `MemoryMax` |
| `PARTYLINE_SYSTEMD_UNIT` | auto-detected | Optional user service unit override for `partyline doctor` when discovery is ambiguous or the service uses a custom name |
| `PARTYLINE_MEDIA_DIR` | `<PARTYLINE_DB stem>/media` | uploaded files, one subdirectory per line |
| `PARTYLINE_CRON_REPORTS_DIR` | `<PARTYLINE_DB stem>/cron-reports` | reports of [cron jobs](cron-jobs.md), one subdirectory per job |
| `PARTYLINE_ADAPTERS_DIR` | `~/.partyline/adapters` | where imported adapter repos are checked out |
| `PARTYLINE_TRANSCRIBE_*` | see doc | optional voice input (model, device, model dir, idle unload, size cap); see [Voice input](voice-input.md) |
| `PARTYLINE_SECRET_<NAME>` | unset | a secret only the server reads, never passed to attached processes; see [Credentials](credentials.md#secrets-only-the-server-may-use) |
| `PARTYLINE_FEATURE_<NAME>` | registry default | switch one feature flag on or off (`1/true/on` or `0/false/off`); see [Feature flags](#feature-flags) |
| `PARTYLINE_FORWARDED_ALLOW_IPS` | `127.0.0.1` | upstream addresses whose `X-Forwarded-*` headers are trusted; set this to your reverse proxy's address or the absolute URLs partyline hands to processes will carry the wrong scheme. See [Behind a reverse proxy](#behind-a-reverse-proxy) |

The optional server config file uses `[server] host` and `port`, plus optional `[instance] name` and `[[asr]]` speech recognizers (see [Voice input](voice-input.md); people can also add recognizers in Settings → Voice, and a settings preset with the same name as an `[[asr]]` table wins); see
[Serving on a specific IP or port](#serving-on-a-specific-ip-or-port) for its search paths and
precedence.

The working-directory `partyline.toml` is relative to the server's current directory. Use
`--config` or `~/.config/partyline/config.toml` for a setting that should not depend on cwd.

When partyline is served by an external ASGI runner instead of `uv run partyline`, that runner
does not call `main()` and therefore does not apply `PARTYLINE_HOST`, `PARTYLINE_PORT`, or the TOML
config automatically. Resolve the settings with `partyline.bind.resolve_bind` and pass the result
to the ASGI server yourself.

Control actions are exposed as REST (`/api/conversations`, `/api/adapters`, `/api/presets`,
`/api/attachments/<id>/compact`,
`/api/attachments/<id>/{resume,screen,keys}` plus `PATCH /api/attachments/<id>`), as are the
coordination surfaces a process needs — files (`/api/conversations/<id>/files`, the
`/images` alias, `/api/media/<id>/{original,thumb,slim,readable}`), the goal, child lines and
reports — so creating lines, attaching processes, editing stopped commands, peeking,
resuming and posting a file are all scriptable from anything that can curl.
The live terminal is a WebSocket at `/ws/attachments/<id>/terminal`. **Chat itself is not
REST**:
sending a message and receiving live updates both happen over the WebSocket at `/ws/<conv-id>`,
so a script that needs to talk on a line has to speak that protocol.

**Stopping partyline.** `POST /api/shutdown` stops the server gracefully — attached processes are
stopped through the normal lifespan teardown, so nothing is orphaned — and `GET /api/running`
lists what would be stopped. Both are also in the UI, as **stop** next to the operator name in
the sidebar footer. Shutdown is refused unless the request comes from this machine, since the
bind address is configurable and localhost-only is not something to assume.

### Review environments

Settings → General → Review environments stores optional repository-specific setup and
test commands in Partyline's database. Use an origin URL or the absolute repository
path when no origin exists, and a repository-relative subpath (default `.`). Nested
subpaths select the longest match for each changed file. Empty setup uses a supported
lockfile; empty test means no command is prescribed. Entries show who set them and when.
Only people can edit these settings in the web client. A root captain can also resolve
reviewer-reported gaps through `captain(op="review_env", args=...)`; changes are posted
on the root line.
