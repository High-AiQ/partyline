# Agent rules (full)

The contract for coding agents in this repository. Depth lives in `docs/` and `skills/`;
this file holds only the rules you must not break.

## What this is

partyline is a local chatroom that attaches real interactive processes to conversations
through ptys. The pty and transcript-tailing design are load-bearing. Read `README.md` first.

| DO | DO NOT |
| --- | --- |
| Partyline never polls; it reacts to events. Deadlines are one-shot timers, keepalives are protocol pings; the browser learns state from websocket/stream pushes (snapshot on connect), never by polling or retry-fetching | Re-check state on a timer, or schedule browser fetches to learn state |
| Keep partyline generic: every behavior follows a general rule (web, DOM, shadow DOM, UI Automation, platform) that any site or project gets; reproduce a site's quirk with a neutral fixture (`x-button`, `example.test`) | Name or special-case a particular website, client project or a site's components (custom-element tags, selectors, URLs, labels) in code, tests, fixtures, comments, docs or commit messages |
| Keep every process a real interactive process in a pty | Substitute a headless invocation or an SDK call |
| Post assistant speech from structured transcripts | Turn terminal screen contents into chat messages |
| Post media and service links as host-relative paths (`/api/media/<id>/slim`) or the LAN host | Post `0.0.0.0`, `127.0.0.1`, or `localhost` URLs; people reach this over LAN or HTTPS |
| React when a reaction says it all: a ❌ on a machine's message wakes that process privately; its other reactions are read on the message (read_messages), not pasted | Expect a reaction to ring the room or leave a transcript line — a reaction on a human's message posts and wakes nothing |

## Layout

- `partyline/server.py` — FastAPI app: REST, WebSocket, and mention routing
- `partyline/adapters/` — built-in process adapters and adapter discovery
- `partyline/db.py` + `partyline/db_schema.py` — SQLite queries, schema, and migrations
- `frontend/` — TypeScript web client: Vite + Svelte 5 + Tailwind (`docs/frontend.md`)
- `partyline/static/` — build output, committed
- `docs/` — depth: `frontend.md`, `restart.md`, `adapters.md`, `lessons.md`, `releases.md`
- `skills/` — procedures: `add-process-adapter/`, `adversarial-review/`, `verify-visual-change/`

| DO | DO NOT |
| --- | --- |
| Regenerate `partyline/static/` with `npm run build` | Edit `partyline/static/` by hand |

## Gates

Full task implementers and reviewers run only tests reaching changed code. Never run the
full suite, e2e suites or whole-suite coverage in a task pair. List the commands and results
in the report. Express is the captain's choice when a task needs no review and no tests,
whether a person says so or the captain decides.

Before a full task commit:

Task sublines run only the tests that reach changed modules and their importers, related frontend tests,
ruff, code-line, media, no-polling and version-policy checks. Run targeted Python tests through
`./scripts/capped-test <test command>`; never run the full suite or whole-suite coverage on a task subline.
Build the frontend only when frontend files changed. List the exact tests in the handoff. A separate suite
subline runs the complete gates below on the merged batch before the PR.

```bash
uv run --locked python -m partyline.task_gates  # prints scoped commands; run those commands
./scripts/check-no-polling
uv run --locked ruff check .
./check-code-lines                             # production files ≤300 lines
./scripts/check-no-media
```

The mapper selects affected Python/helper/packaging tests and matching Chrome Node tests.
Unknown paths get lint and “no direct tests; covered by the suite run”, never a full-suite
fallback. Frontend changes get format/lint on changed files, check, related Vitest tests
and build; commit the generated bundle.

After tasks are accepted, start one **suite** subline on the entire merged batch before
creating its PR. Only that line (or a person outside Partyline) runs full gates:

```bash
./scripts/capped-test                           # parallel full suite, 4 GB memory cap
uv run --locked coverage report                 # ≥90% combined statements + branches
cd frontend && npm run verify && npm run build
node --test partyline_chrome/*.test.js
# Run all repository e2e suites too (partyline: tests/ui/).
```

Run backend tests and frontend builds sequentially. A full or express task calling
`./scripts/capped-test` without test arguments is refused; use the scoped gates. Suite
runners report each suite's pass/fail and best-effort failure attribution. The captain
reopens responsible tasks or arranges fixes scoped to the reported failures. The follow-up
suite runs only the previously failing tests and tests affected by the fixes. Repeat the
full suite for broad or high-risk fixes, or when a person requests it. The captain then
pushes and opens the PR from the passing integration branch. Suite runners never push or open PRs.

A hung allocating test has twice taken this whole machine down (19 GB and 31 GB incidents,
`docs/lessons.md`); `./scripts/capped-test` exits 137 when a test *allocated without bound*,
not when an assertion failed. The 300-line cap is a context budget, not a style rule.
Vitest automatically sizes its workers for the cgroup memory limit and a 4 GiB budget.

| DO | DO NOT |
| --- | --- |
| Run the suite only through `./scripts/capped-test` | Run the test suite uncapped on a developer machine |
| Clear inherited `PARTYLINE_*`, then set `PARTYLINE_DB=/tmp/<run>.db` for gates | Let imports fall through to `~/.partyline.db`, where another branch's migration can alter the schema |
| Run tests through `./scripts/capped-test`, which clears inherited Partyline connection variables and sets a fresh temporary database | Let test imports inherit the live service's database, API coordinates, token, or media directory |
| Finish frontend builds before starting the backend suite, or build after it finishes | Rebuild `partyline/static/` while backend tests read its build manifest |
| Tests fake time: inject clocks, patch timeouts, resolve events | Wait out a real timeout, poll, startup delay or sleep in a test |
| Refuse to run tests unless `memory.max` inside the transient scope or inherited child `RLIMIT_AS` proves the cap; put every Linux attached process in its own verified systemd scope (default 4G, configurable with `PARTYLINE_PROCESS_MEMORY_LIMIT`) | Run a suite or attached CLI when its effective memory cap cannot be verified |
| Check installed Partyline services for `OOMPolicy=continue` and finite `MemoryMax` below host RAM; for foreground launches, create a scope automatically and verify `memory.max` and `memory.oom.group=0`; verify attached-process scopes by reading `memory.max` | Require a service installation for the documented quick start, or rely on an unverified memory setting |
| Use a temp `PARTYLINE_DB`, FastAPI `TestClient`, and fixture transcripts | Let a test touch a real database, port, or CLI |
| — | Run `tests.test_grok_adapter` bare on the dogfood machine |
| Mark a genuinely uncoverable line `# pragma: no cover` with a reason | Omit files from coverage |
| Prefer a plain unit test | Write a browser test (`tests/ui/`) except for layout, hit-testing, or two-sided protocols |
| Split files along functional boundaries at the 300-line cap | Grow `line-length-exceptions.txt` — it is frozen debt |
| Upload screenshots, mockups and renders to the line (`upload_file`/`upload_files`) or keep them in `/var/tmp` | Commit them (`.png`, video, `.pdf`, archives, anything over 1 MB) — `scripts/check-no-media` and the `no-media` CI job fail any commit that adds one, even if a later commit deletes it; only `media/` and `tests/fixtures/` are allowed |
| Look at every visual change; prove invisible ones with `skills/verify-visual-change/SKILL.md` | Claim a visual change is verified from reading code |

## Frontend

partyline installs as a Python package, so a fresh clone must never need Node — the built
bundle is committed. TypeScript is strict through compiler and ESLint. Full conventions:
`docs/frontend.md`.

| DO | DO NOT |
| --- | --- |
| Run scoped frontend gates on task lines; run full `npm run verify` on suite lines; rebuild `partyline/static/` and commit the bundle | Ship frontend changes without the rebuilt bundle |
| Prefer Tailwind utilities for component looks; depth in `docs/frontend.md` | Grow scoped `<style>` for layout/color/typography Tailwind already covers |
| Give every boundary-crossing value a named contract — Zod in the browser, Pydantic v2 on the server | Use `any`, double casts, or blanket suppressions |
| Keep the release version single-sourced in `partyline/__init__.py` | Treat `static/build.json` as anything but a bundle identifier |

## Run

```bash
uv run --locked partyline                                                  # default bind
PARTYLINE_DB=/tmp/<you>.db PARTYLINE_PORT=864x uv run --locked partyline   # throwaway
```

Killing by pattern-matching the word partyline across every command line (the full-cmdline
form of pkill) matches the instance hosting your own conversation and your own shell. The
literal command is deliberately not written here: Grok's shell guard refuses any script that
quotes it, including a captain's brief that copied this rule.
The same holds for any pattern kill (`pkill -f`, `killall`): every attachment runs
under one uid, so the pattern reaches other lines' processes. Kill by pid from your
own tree — the memory warning names your largest children by pid — or use
`POST /api/attachments/<id>/signal {"pid": N}`, which refuses anything that is not
your descendant.
Find the pid that owns the port instead:

```bash
ss -ltnp | grep 8643        # → users:(("partyline",pid=NNNNN,...))
kill NNNNN
```

| DO | DO NOT |
| --- | --- |
| Test against a throwaway database and port — one per person | Point anything at a real local database |
| Keep secrets in `.env` | Put secrets in shell profiles, source, or commits |
| Kill the pid that owns the port | Ever kill by matching the word partyline across all command lines |

## Working on partyline from inside partyline

This project is developed through a running copy of itself, and a careless restart drops every
participant including you. The procedure is `docs/restart.md` — read it before filing a restart
request.

| DO | DO NOT |
| --- | --- |
| Before planning from a stale clean checkout, the captain refreshes its attached checkout with `git pull --ff-only`; after merge, the captain fast-forwards it, verifies `git rev-parse HEAD`, syncs with the extras the server uses (`uv sync --locked --extra voice --extra voice-gpu` for GPU voice; `--extra voice` for CPU voice), then requests a restart; use HTTPS with `git -c credential.helper='!gh auth git-credential'` if fenced SSH is unavailable | Ask the person to pull; skip a dirty-checkout ask; reset, stash, or discard in a person's checkout |
| File a restart request; use human approval or explicitly delegated local operator approval (`docs/restart.md`) | Restart without saving the fleet-wide recovery plan |
| Trust the automatic mid-turn mark and private continue notice to resume interrupted work | Delay approval waiting for every participant to go idle first |
| Prove recovery afterward: identity, continuation receipts, live attachment state | Report success without checking `/api/running` |

A durable rule given by a person must be written into partyline doctrine, not kept only
in an agent’s private memory.

## Self-learning

A surprising failure must become a durable lesson. The full protocol and the distilled
patterns live at the top of `docs/lessons.md`; read it when an incident feels familiar —
most of them rhyme.

| DO | DO NOT |
| --- | --- |
| State the false assumption, add a regression test or guard that fails against the old behavior, and record it in `docs/lessons.md` | Fix a surprising failure and move on without a durable lesson |

## Adapters

Rules and depth: `docs/adapters.md` and `skills/add-process-adapter/SKILL.md`.

| DO | DO NOT |
| --- | --- |
| Tail the process's structured transcript | Post raw screen contents |
| Locate and *claim* the transcript unambiguously | Let two attachments resolve the same transcript |
| Give each attachment a claim marker of its own and relay no transcript speech until the session records it | Adopt a session by directory scan order or mtime, or relay one carrying another attachment's marker |
| Send pty input as bracketed paste then Enter | — |
| When a CLI crashes before creating a transcript or session, ask a person to check the host kernel log (`dmesg` or `journalctl -k`) around the failure time | Treat a fenced process's inability to read the kernel log as evidence that the kernel was healthy, or infer a provider cause from a generic no-session timeout |
| Ship the adapter's own tests | Run the vendor's CLI in tests |

## The write fence

Every attached process runs inside a platform sandbox where managed
repositories and the Partyline database are read-only by default. Full
detail: `docs/write-fence.md`.

| DO | DO NOT |
| --- | --- |
| Launch fenced by default and fail closed — no bubblewrap means no process | Start a process unconfined, or treat the flag as a permanent off switch |
| Protect active managed repositories and the Partyline database by default; grant extra write scope only by person or captain-above decision | Assume an unknown repository is protected, or let a line widen its own scope |
| On Linux, share Git through the private ref mirror; on Windows, grant only the assigned `line/<slug>/work` ref directory; see the platform details in `docs/write-fence.md` | Bind the parent `.git`, another checkout, or a sibling line's metadata writable |
| Review the child’s reported SHA in a Partyline-managed review worktree; mirrored refs are private per line and shared by its processes | Judge a child’s progress from its worktree as seen by the captain: accepted refs can make newer committed work appear uncommitted |
| Replace a CLI sandbox that cannot nest (codex's bwrap) with `fence_args`, only while fenced | Run two sandboxes at once, or leave a CLI's sandbox as the only one on an unfenced host |

Write-set requests accept `{"path":"/absolute/path"}` or `{"paths":["/absolute/path", ...]}`.
Several paths are one decision, and a later request merges into the pending request; file every path the work will need in the first one, or have the captain pre-grant them with `create_task(write_set=[...])`. Read the
API response: `already_granted` means no banner was opened; re-attach or restart the worker to
pick up a widened bind. A refusal names the paths that were not filed and the corrective action.
If no root captain in the chain can grant every path, the request is person-decided from filing
time and the banner must not mention the captain with unusable decision links.

## Process and releases

| DO | DO NOT |
| --- | --- |
| Append new idempotent entries to `MIGRATIONS` in `partyline/db_schema.py` for schema changes | Edit an already-applied migration entry |
| Write one-line Conventional Commits — `type(scope): subject` with `feat`, `fix`, `docs`, `refactor`, `test`, `chore` | Add a commit body |
| Bump semver in `partyline/__init__.py` in the same commit: feature → minor, fix → patch, breaking → major | Bump for docs, test, refactor, or chore commits |
| Branch and open a PR; pass `backend`, `frontend`, `code-line-limits`, `conventional-commits`, `version-policy` | Push to `main` — it is protected |
| For full tasks, ensure an adversarial review in a throwaway worktree pinned to the exact SHA is completed before accepting — the same bar for a child line's branch/report and a same-line worker's hand-off — and review again at your own scope when work pops up, reusing evidence only for the same unchanged SHA (`skills/adversarial-review/SKILL.md`) | Review on a shared workbench or a mutable branch, accept a report or a delegate's "done" without the review having happened, or treat a lower captain's acceptance as your own |
| On a captained line, push only as the captain, after review; a worker commits locally and hands over the SHA | Let a worker push on a captained line, or push before the review is completed |
| Let CI create tags — tags are the release record | Hand-create a GitHub Release (`docs/releases.md`) |
| Before clearing a goal, detaching the final workers, or retiring a line, persist every deliverable, asset, and piece of unfinished work in its intended durable repository or application storage, or an accessible handoff location; verify the read-back and record the locations in the handoff | Rely on a git commit for generated non-git assets, leave a temp directory, worktree, or child-only upload as the sole copy, or run destructive cleanup over unfinished work instead of preserving it and reporting the blocker |
| Once every task is merged and released, or the captain is completely blocked waiting on a person, the captain detaches every other process on its tree — implementers, reviewers, sub-captains and helper processes (`POST /api/conversations/<id>/attachments/close`, which leaves the caller attached); no worker stays attached "standing by". The captain itself stays attached: it detaches only when a person explicitly tells it to (`DELETE /api/attachments/<id>?told_by=<handle>`) or through a captain handover. Retire finished child lines (`DELETE /api/conversations/<child-id>?stop_processes=true`); before detaching an unresponsive process, peek at `GET /api/attachments/<att-id>/screen?lines=40` or its transcript tail and detach only when sure it is stuck | Leave idle workers and finished child lines running after the goal is cleared, detach a process you never confirmed stuck, detach yourself because you are idle or asked a person a question, or schedule your own detach with a sleep or background timer |
| Restart a raw emitter with `DELETE /api/attachments/<id>`, `PATCH` its command where authorized, and `POST /api/attachments/<id>/resume`. Raw attachments have Emitter automatically | Require a matching preset to resume a raw emitter, or staff an implementer, reviewer, or captain from an Emitter preset |
| The root captain inspects `retirement-preview` and decides explicit `force_discard` with its token for obsolete strict descendants; preserve deliverables first and retain the returned recovery refs/audit ID (`docs/hierarchy.md`) | Request human UI cleanup when the root can make the authorized retirement decision itself; give non-root captains the override |
