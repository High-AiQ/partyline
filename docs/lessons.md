# Lessons: the false-assumptions ledger

## 2026-12-20 — Desktop controls need independent release paths

A non-activating window can miss a release outside its bounds. Pair physical
push-to-talk presses and releases only in the global hook. Retry refused key-up
records and retain failed releases across socket replacement. Test long typing
against the acknowledgement deadline with coarse timer steps. Monitor
capture support alone does not guarantee border configuration support, so
use default borders on older builds. See `tests/test_helper_drive_*.py`.

## 2026-12-20 — A second interruption can cancel key cleanup

A click during a modifier release cancelled the cleanup itself. Keep each key
tracked until the helper confirms release, protect cleanup from subsequent
pauses and keep the socket reader available for acknowledgements and emergency
stop. The event-gated tests in `tests/test_desktop_drive_engine.py` interrupt
a blocked release with both modifiers down.

## 2026-12-20 — Desktop takeover must change who can act

Cancelling a directive left the same process free to submit another. Transfer
control to the person before yielding on takeover. Serialize replacement of
each helper socket through registration so delayed cleanup cannot overwrite
the connection receiving acknowledgements and physical input. Require a
newline before executing a streamed command and mark the next frame boundary
when its acknowledgement arrives. The desktop drive engine, route and
reconnect tests cover these cases.

## 2026-12-20 — A quoted author may have left the line

Treating every quote as an address suppressed delivery to the only live listener
when a person replied to another person or a departed agent. Only a live agent
author supplies an implicit address. Keep the ordinary solo rule for other
quotes, including pending replies whose original has since disappeared.
See `tests/test_message_replies.py` for live, held and resumed delivery.

## 2026-12-18 — A continuation can arrive after its restart deadline

A staged digest can reach the CLI even when its transcript uses different line
endings. Normalize line endings on both sides before matching. A restart
deadline leaves an unconfirmed activation blocked, but a late receipt or a
completed turn from the current owner can release that block. Track the reason
so a turn completion during a process swap leaves the swap's block in place.

## 2026-12-17 — A fresh CLI session can inherit an attachment log

Compaction rotation clears the session ID but keeps the attachment ID. Antigravity
could read the old conversation before the new process truncated its log, replay
old checkpoints and miss live replies. Mark the log before every spawn and read
only this activation's writes. A transcript claim can appear after historical
records, so also reject checkpoints dated before a fresh spawn. See
`tests/test_antigravity_adapter.py` for append and rewrite cases.

## 2026-12-16 — Startup can register a process while detach awaits confirmation

An empty adapter slot at the start of a detach said nothing about who owned it
at the deadline. Expiring a running replacement revoked its machine access and
silenced its replies. Hold the attachment lock from the old detach through
registration of the new adapter. Release it before announcing or delivering
queued messages so a startup dialog cannot block detach. Recheck ownership
around spawn and resolve the adapter again after every confirmation wait.
See `tests/test_compaction_rotation.py`, `tests/test_stale_live.py`
and `tests/test_line_process_routes.py`.

OpenCode 2.5.1 also records interruptions as typed errors without a name.
Match exact interruption labels before reporting failures. Completed tool and
reasoning steps can show progress without producing speech. Both cases have
transcript fixtures in `tests/test_opencode_v2_adapter.py`.

## 2026-12-15 — Formatting a wake twice consumes its stateful riders

Wake receipt tracking assumed a second digest format would reproduce the first.
Formatting consumes change-deduplicated riders, so the PTY paste lost context and
could fail to match its receipt. Format once and use the same body for the paste
and its receipt. On resend, wrap the saved body with a fresh marker and let a
transcript record from either attempt settle the wake. Regressions live in
`tests/test_antigravity_adapter.py` and `tests/test_opencode_v2_adapter.py`.

## 2026-12-14 — An empty preset file clears the catalog

Creating a missing file for a read-only fence bind looked harmless because
SQLite sidecars can start empty. An empty preset file explicitly clears the
catalog. Let the preset store restore its last valid document under the writer
lock before binding it. See `tests/test_preset_store.py`.

## 2026-12-13 — Host HEAD can lag the shared index and suite picks can change SHAs

Retirement assumed host HEAD described the files a fenced worker committed and that a
merged patch always retained its SHA. A private ref can advance alone, and a suite
cherry-pick can change the committer timestamp. Check the index and files against the
mirror and verify every missing patch against upstream history. Git skips merges in
`git cherry`, so compare the results with the complete missing commit list. See
`tests/test_retirement_reconciliation.py`.

## 2026-12-06 — Workspace trust overlays can swallow the first turn-end paste while briefing runs

The false assumptions were that `--prompt-interactive` implied `agy` had already dismissed its
workspace trust prompt for a new worktree, and that a reviewer ending its startup hello turn
while its review request was still queued counted as a stalled review. In a fresh worktree,
`agy` ran the briefing turn in the background behind the trust dialog, so the first flushed
paste at turn end was ignored while the trailing Enter dismissed the trust dialog instead, and
emitting `ENDED` before posting the reply left `return_path` scheduling a stall notice for the
hello turn before the review wake was even delivered. Antigravity now passes session-only
`--settings` trusting the attachment's `cwd` and posts final `PLANNER_RESPONSE` speech before
emitting `ENDED`, and `return_path` / task stall settlement defer whenever a queued or
pre-claim delivery is still pending. Regressions in `tests/test_antigravity_adapter.py` and
`tests/test_reviewer_progress.py` cover trust settings, post-before-ended ordering, and
pending-wake stall suppression.

## 2026-12-05 — Pre-ready PTY pastes race CLI startup and lose transcripts

The false assumptions in the Antigravity adapter were that a freshly spawned CLI could receive
wakes via `deliver()` before its transcript was claimed, that a fixed 4-second delay was enough
before pasting the initial briefing, and that a sessionless resume could skip sending a briefing.
When a task line immediately posted a mention right after spawn, `deliver()` pasted into the
booting PTY while startup terminal probing consumed bytes and concurrently interleaved with the
briefing paste, leaving no conversation created and transcript discovery timing out after 45s.
Fresh starts and sessionless resumes now pass the briefing on argv via `--prompt-interactive`,
`deliver()` returns `False` until `mark_ready()` has opened (letting delivery credit repool
early wakes cleanly), and `send_keys()` serializes writes and recognizes collapsed paste chips.
Regressions in `tests/test_antigravity_adapter.py` cover readiness gating, argv briefing,
collapsed paste chips, and paste serialization.

## 2026-12-04 — A missing managed checkout still identifies its repository

The false assumption was that a missing archived cwd carried no recovery information, and
that every existing managed cwd belonged to the outer repository. A missing worktree path
still names its managed root; an existing nested checkout must be resolved directly by Git
before using that prefix. Otherwise recovery can miss nested registrations or inspect the
wrong repository. Recursive retirement must also capture repository roots before auxiliary
records are deleted, then batch only completed lines. Regressions in
`tests/test_worktree_recovery.py` and `tests/test_retirement_auxiliary.py` cover these cases.

## 2026-12-02 — Inotify instances are process-wide scarce resources

The false assumption was that one inotify instance per watcher was cheap. Many transcript
watchers in one process can exhaust the host's per-user instance limit even when each watcher
holds only a few paths. Share the descriptor per event loop, route by inode descriptor while
retaining every path alias and subscriber, and wake every subscriber on queue overflow so owners
rescan. `tests/test_file_notifications.py` covers shared setup, alias release and overflow fan-out.

## 2026-11-23 — OpenCode assistant content can move into part rows

The false assumption was that a completed assistant row always held its text inline.
OpenCode 2.4 defaults to ordered `session_part` rows and leaves `content` empty, so
settling the envelope alone dropped a completed reply. Read both formats, including
mixed rows after a downgrade, and filter reasoning and tools as before. The redacted
PTY fixture and isolated-store regression cover the new shape.

## 2026-11-20 — Callable tool changes reach the MCP role matrix

The task gate mapper missed the role matrix because the captain tools were the second name
in a combined import. Keep catalog dependencies explicit in the contract tests and verify
their selection with `tests/test_task_gates.py`. When a tool is added, update the matrix for
each authorized role and exercise the advertised dispatcher.

## 2026-11-20 — Task staffing is enforced in SQLite as well as the API

Allowing an auxiliary attach through the HTTP guard still hit the database trigger that
restricted each task to its implementer and reviewer. Update both guards when changing
allowed attachments. `tests/test_emitter_attachments.py` verifies that task lines admit
emitters and reject extra worker and captain seats at the database boundary.

## 2026-11-18 — Wrapper tool labels hide Codex screen calls

The false assumption was that every adapter's response labels identify screen operations. A Codex
`exec` label hid those operations, leaving token totals empty even when screen calls were recorded.
Use recorded call completions and response boundaries on the same attachment for Codex attribution.
`tests/test_computer_usage.py` covers delayed telemetry, multiple attachments, and window boundaries.

## 2026-11-17 — A failed task workspace is not an absent repository

The false assumption was that `place_task` returning `None` after a failed nested worktree add
could safely use ordinary child placement. That fallback created only the platform worktree,
leaving selected suite repositories without workspace rows or paths. A failed add now retains a
retryable task identity with a repository-specific `creation_error`, rolls back partial placement,
and never starts a worker in that incomplete checkout. Reopening a blocked suite can replace its
batch and repair missing selected worktrees without switching shared checkouts. The punctuation
and nested `develop` layouts pass; injected add failure reproduces the fallback cause in
`tests/test_suite_placement_recovery.py`. Independently, discovery and persisted workspace keys
must compare the same Git/filesystem identity: symlinked nested repositories reproduced delivery's
409, while subdirectory and linked-worktree roots failed discovery earlier. Task tags also denote
the whole per-repository `base_sha..accepted` range, not just the accepted tip; explicit SHAs remain
single commits. Both behaviors have temporary-repository regressions.
The task range can also contain unrelated upstream history when a task merges or rebases onto
the default branch. Exclude merge commits and both fetched and local default-branch history
before generating picks; otherwise the runner receives empty picks or merges needing `-m`.
`tests/test_suite_batch.py` covers merges, rebases and a local default ahead of its remote ref,
and cherry-picks the resulting task-only batch onto the default branch.

## 2026-11-17 — A null outer repository is not a retirement failure reason

The false assumption was that a forced-retirement catch-all could hide arbitrary exceptions without
making the operation unactionable. A plain multi-repository task container and an empty merged orphan
legitimately preview as `git: null`; an OS failure while removing that container then became a bare
409 with no line, step or reason. Keep the failing line and operation in the execution context,
return bounded OS/Git diagnostics with credentials redacted, and name missing workspace registrations
as preview and retire blockers. Regressions cover clean plain/nested task retirement, read-only removal,
archive exceptions, stable preview tokens and detail propagation through MCP and `agent_client`.

## 2026-11-17 — Layout coordinates are not backend node identity

The false assumption was that unchanged backend identity also required unchanged raw bounding-box
floats. Fractional layout noise and legitimate movement after focus or scroll then refused a safe
node. Prove the backend node, epoch, document and connection; at mouse dispatch obtain visibility,
hit test and the live point. DOM rectangles use frame-local coordinates, whereas mouse input needs
main-frame viewport coordinates: take the dispatch point from the proven backend node's CDP box
immediately after the identity/hit proof, including frame/viewport transforms. Never authorize a click
using the read's stale coordinates.
Tokens bind identity without position, so another capture cannot turn movement into a false refusal.
Legacy ancestry events lack property detail and still need conservative barriers with source/subtree
diagnostics. Fake regressions in `tests/test_cdp_identity.py` cover movement, jitter, unsafe points,
replacement, disconnection, document loss and offset/transformed frame coordinates; recipe fakes
cover visibility and hit testing.

## 2026-11-17 — Attachment descendants are part of handover runtime

The false assumption was that every descendant other than a narrowly recognized CLI launcher was
an independently actionable background job. An adapter's server, wrapper, daemon and transient tools
can stay alive until detach, so requiring their completion before detach creates a circular wait.
Transfer the entire attachment tree by ancestry, regardless of executable names. Inspect only owned
jobs outside that tree for decisions, ignore zombies and vanished/unreadable commands, and include
state and birth time in the server's inventory. Bound notices at whole entries and preserve their
completion instructions through MCP. Fake process tables in `tests/test_handover_runtime_jobs.py`
cover the tree, inventory, repeated-notice and guide contracts.
Missing batch-listing facts are not evidence of exit: fall back to per-PID command inspection and
retain actionable jobs with unavailable state/birth time. A runtime helper that daemonizes outside
the attachment tree remains an owned job requiring acknowledgment, since ancestry cannot distinguish
it from a detached background job. Bound file details per entry so a long path list cannot hide the
job's PID, command, state and birth time.

## 2026-11-17 — Browser fixtures must follow intentional protocol changes

The false assumptions were that an empty line could accept human sends, that opening a line made
only one detail request, and that a styling class remained on the outage banner. Browser tests now
attach a real idle PTY before sending, distinguish the fast snapshot from Git enrichment, and assert
the visible shutdown notice plus wire state. Process-control fixtures replace preflight and disable
the write fence only in their throwaway server, so nested namespace restrictions do not decide UI
results. The six wire/message UI modules cover these properties. Response observers collect data in
Python instead of calling Playwright synchronously from inside its own response dispatch; re-entry
could race Waiter listener cleanup and produce a misleading `KeyError` during the resync control.

## 2026-11-17 — Whole-page quiet does not prove whether one CDP target is safe

The false assumption was that a live page must stop producing DOM mutations before an element action
can proceed. A continuously changing unrelated subtree defeated every whole-window barrier and then
held the failure answer behind another tree walk. CDP actions now re-prove the original backend node,
connection and document identity immediately before input; reads retain their churn metadata.
`tests/test_cdp_identity.py` covers unrelated churn, related changes, movement, replacement, document
changes and the bounded, unmarked failure picture with fake time. Reload reattachment errors also use
the existing actionable extension-refusal explanation, covered by `tests/test_extension_fallback.py`.

## 2026-11-15 — A path-bound UIA ID is not a persistent comparison identity

The false assumption was that a new helper ID necessarily means a control appeared. UIA helper IDs bind
runtime identity to the control-view path, so inserting a popup before existing siblings re-IDs those
siblings and their subtrees. Pair unmatched non-provider rows by type, name, automation ID and duplicate
order for the diagnostic diff; keep provider identities authoritative and native dispatch IDs unchanged.
`tests/test_point_delta_identity.py` covers sibling insertion, shifted subtree state, duplicates, actual
removals and provider replacement through both helper compaction and server formatting.

## 2026-11-15 — Bounded tree parts do not make a bounded action reply

The false assumption was that two ordinary tree reads could safely ride together on a point reply.
Their individually paginated results can exceed the helper socket's message limit when combined. Diff
locally and cap the changed rows and wire bytes before sending. Read-only diagnostics also need a budget
separate from starting input, and settling must reserve a final read instead of spending the whole budget
waiting for quiet. `tests/test_point_delta.py` pins large and Unicode-heavy payloads; fake-clock regressions
in `tests/test_point_feedback.py` pin slow consent and continuously changing windows.

## 2026-11-15 — Events during a click do not prove a page is still changing

The false assumption was that an event arriving during a quiet barrier invalidated its eventual quiet
result. That made successful popup clicks look inconclusive. Point actions now wait on the existing
change events, compare read-only observations, and return actionable changes before pixels. A raw child
HWND is also not a wrong-window verdict: GA_ROOT ownership determines the landing. Regressions in
`tests/test_point_feedback.py` cover settled and continuously changing actions on both routes.

## 2026-11-15 — A checked cursor point is not proof of the dispatched pixel

The false assumption was that normalising physical coordinates with `65535 / (size - 1)` preserves the
pixel that WindowFromPoint checked. Windows expands absolute input over half-open virtual desktop pixels;
truncation could land one pixel before the intended point. Aim at each physical pixel's centre using
65536 and the desktop size, retaining negative monitor origins. `tests/test_point_landing.py` pins the
snapshot-to-screen-to-input round trip at 100%, 125%, 150% and 200% DPI. Replies retain the raw hit handle,
foreground observations and a marked crop on unchanged outcomes, so completion alone is not evidence of
an effective page click.

## 2026-11-15 — A restart that resumes a session is not a fresh context

The false assumption was that a new runtime owner meant the process had a new context. A Partyline
restart changes activation ownership but resumes the same CLI session, whose earlier compactions
still contribute context rot. Track compactions in a durable context epoch that advances only on a
fresh CLI session; keep the thrash window activation-scoped, and let an already-due resumed process
rotate at a safe turn end after sequential reattachment. Regressions in
`tests/test_compaction_events.py`, `tests/test_attachment_resume.py` and
`tests/test_compaction_rotation.py` cover this boundary.

## 2026-11-15 — An installer step runs the previous helper, not the new one

The false assumption was that every helper the installer finds knows the newest commands. The upgrade's
stop step runs the already installed executable, so a new `suspend-chrome` call sent to a 1.4.x helper was
refused as an unknown command and the installer reported the helper as still running. Steps that call the
installed helper must be gated on evidence that it has the capability (here, the Chrome native host
registration that only 1.5.0+ writes); `tests/test_windows_packaging.py` checks the gate.

## 2026-11-15 — Zero-size boxes do not negate AX exposure

The false assumption was that zero width or height meant an AX-exposed control should disappear.
Styled checkbox inputs can use visible labels, and links can wrap floated content while their own
boxes have no height. Keep AX-exposed controls, state and parent links; apply supplemental DOM
visibility filtering only to newly discovered candidates. Bounded text fallback is needed only when
AX, `aria-label` and `title` provide no name. Regressions in `tests/test_cdp_focusable.py` retain
zero-size controls and children, and prove named AX controls avoid extra detail calls.

## 2026-11-15 — Reload and recovery intent need durable termination conditions

The false assumptions were that a runtime reload necessarily changes the running extension’s
version and that ending an update pause is enough to end an abandoned grant. Review probes
restarted a worker with unchanged files and found repeated reloads, then expired an offline
update and found its grants still in the database. The extension now records a version limit
in local extension storage before reloading; server abandonment revokes database and in-memory
grants and reports that access ended. The deadline shares the supervisor’s install and rollback
budgets. Node restart regressions and `tests/test_screen_helper_updates.py` cover both failures.

A related probe failed supervisor launch after a recovery snapshot was saved. That intent made
the next connection report a successful update which had never happened. Pre-exit failure and
cancellation now remove the snapshot and staged installer and restore every previously active,
still-valid access gate. The supervisor’s event is persisted before it starts, and the recovery
regressions cover failed launch, failed persistence and cancellation after snapshot creation.

## 2026-11-15 — Runtime lifecycle hooks must allow runtimes without a screen hub

The false assumption was that entering the server lifespan always supplies a screen hub. Cleanup
fixtures deliberately construct a runtime without screen routes. An unconditional updater-start
call failed before their housekeeping event, leaving the test waiting for a signal that could never
arrive. Update deadlines now start and close through guarded startup/shutdown hooks. The existing
`test_startup_yields_and_reattaches_while_housekeeping_is_blocked` regression exercises this runtime;
helper-update tests separately cover arming and cancelling deadlines on a real hub.

## 2026-11-15 — Completion state must precede the message that can acknowledge it

A helper recovery response can return while its send coroutine is still yielding. Assigning
`recovered` after sending `helper_update_restored` could discard that acknowledgment and make
a successful update roll back. Recovery now stores its completion state before sending; the
fake transport regression checks that state from inside the send itself. Register response
state before any awaited write that makes a peer able to answer.

## 2026-11-15 — A patched config reader does not redirect a separately imported writer

The false assumption was that patching a preference module's `config_path` also redirected
`save_config` imported from another module. Its implicit default resolved the writer's own path,
so a new test wrote a credential-free fixture to the ordinary helper config location. That fixture
was removed after checking its exact contents. Preference writes now pass the resolved path explicitly;
the regression reads back the opt-in and failed-version marker from a temporary config and verifies
that existing credential fields survive. Every test seam must control both reads and writes.

## 2026-11-15 — Native window pointers need discovery before attach

The false assumption was that a safe owned dialog's HWND could be passed directly to
`screen_attach_window`. Standing attach consumes a current window identity and lifetime marker
registered by `screen_windows`; a bare HWND is refused before that discovery. CDP dialog pointers
and their documentation now state the complete sequence. The fake-only regression in
`tests/test_cdp_dialogs.py` follows the returned pointer, proves attach fails before discovery,
and then runs the real discovery and attach functions with fake native boundaries to obtain a grant.

## 2026-11-15 — A lock-holder probe can race the process it is discovering

The false assumption was that `InstanceLock.holder()` is read-only. When the lock is free it
briefly acquires it and rewrites the PID file; a Chrome-started native host can lose that race and
exit before hello. Discovery now reads the PID file, checks process exit with a zero timeout, and
requires the endpoint to name that same PID. The regression in `tests/test_native_host.py` starts a
real host lock owner during the liveness probe and verifies that discovery never takes its lock or
pairs a stale endpoint with a replacement host. Win32 structures used in shared DLL `argtypes` also
live at module scope, covered by `tests/test_helper_ctypes_types.py`.

## 2026-11-15 — Chrome profile visibility and native-port disconnects need real contracts

The false assumptions were that one visible extension window proves HWND identity and that
`Port.disconnect()` fires `onDisconnect` on the calling port. Other profiles and incognito windows
can share Chrome's PID while being invisible to the extension. Mapping now checks the active tab
and ambiguity in the native HWND list. A single local port-close path gates and detaches capabilities
for both explicit disconnects and remote events. Regression tests cover hidden-profile collisions,
held attachments during decode errors and installer suspension, and toolbar recovery with a fake
whose local disconnect does not fire an event. Chrome's debugging-bar Cancel also requires a fresh
window share; transport reconnects cannot restore the cancelled grant.

## 2026-11-15 — Native-port lifetime is longer than helper request IDs

The false assumption was that a CDP request ID identifies the same caller throughout a native
messaging connection. Chrome keeps that port alive across helper restarts, while each helper starts
its request counter again. A late result could satisfy a new helper's unrelated call. The bridge now
allocates native request IDs for the port lifetime, maps them back only to their owning authenticated
connection, and drops results from departed callers. The regression in `tests/test_native_host.py`
injects both an unknown old result and a result owned by another connection before the fresh reply.

## 2026-11-15 — Audit redaction tests must distinguish identifiers from content

The false assumption was that a short file-content substring could never appear in a random media
UUID. A legitimate ID contained that substring and made the audit test fail. The regression in
`tests/test_cdp_file_input.py` uses a deterministic overlapping ID and checks the parsed audit's
exact permitted fields, rather than searching the serialized record for incidental characters.

## 2026-11-15 — Capability flags must survive response serialization

The false assumption was that adding a flag to attachment capability state made it visible to MCP.
FastAPI silently dropped `window_access` because the response model did not declare it, hiding standing
window tools despite an authorized connected helper. The real-route regression in
`tests/test_capability_window_route.py` exercises inherited access through MCP and guards the response
model against missing capability assignments.

## 2026-11-15 — Filters are text, and screen refresh is separate from chat delivery

The false assumptions in multi-line window access were that Space always means selection in a
combobox and that snapshot errors mean a chat socket is dead. Typing a multiword filter must never
change desktop permission: Space toggles only with an empty filter, while Enter explicitly selects a
filtered option. Screen refresh now runs after chat delivery with independent error handling and one
owner-state calculation across every tab. Regression tests type a multiword filter without a save,
throw from snapshot construction and delivery without evicting chat sockets, and verify owner isolation
and shared computation across lines.

## 2026-11-15 — Standing access needs local revocation and an explicit line binding

The false assumptions were that stopping capture finishes promptly, that every paired helper has a
line root, and that a grant's line identifies every caller. Pause now revokes local gates and cancels
calls before awaiting cleanup, with disconnect running independently. Settings lets the verified
paired person authorize a line root for account-wide helpers; unknown owners stay denied. Inherited
actions keep the calling subline through transport and local audit. Regression tests in
`tests/test_standing_access_fixes.py` block cleanup on events, exercise Settings and legacy pairing,
reject other people and machines, and route a child action through a parent grant into the helper log.
Removing server authorization alone does not clear a helper's local gates, outline, subscriptions or
tray label. Person-side binding changes must also send each standing grant's revocation to the helper;
helper-originated toggle-off can remain quiet because it has already revoked locally. The real-route
regression in `tests/test_standing_scope_revocation.py` feeds those messages into helper dispatch and
checks local cleanup while preserving explicitly shared windows.

## 2026-11-15 — A native restore attempt is not a foreground guarantee

The false assumption in CDP commit `45143c01` (integrated as `c55eb919`) was that the native
UIA test could unconditionally require its foreground fixture after each action. The outline
change shipped in 2.121.0 attempted restoration but explicitly allowed Windows to refuse it:
`WindowsProvider.restore_foreground` returns false, and the original native test then checked
that the target remained foreground with truthful observations. That restore method, SetValue
binding and force path are unchanged in the release integration. The new unconditional assertion
created the regression; it was not evidence that latency or CDP removed a restore call. Keep
background-read/cursor assertions and check successful restoration when reported, while accepting
an accurately reported refusal. Portable regression `tests/test_uia_worker.py` dispatches SetValue
with fake Win32 z-order/activation refusals and verifies observations plus input-queue cleanup.

## 2026-11-15 — Native query candidates are broader than exact server answers

The false assumption in the Windows filtered-read test was that an exact multiword query
also produced an exact native name condition. To accommodate name normalization, the helper
searches a safe token: `=Snapshot button` becomes a substring search for `snapshot`, so both
Snapshot button and Snapshot checkbox are candidates. Ancestor child caches reconstruct paths;
those cached siblings are not emitted unless they are candidates or ancestors themselves.
The server applies the full anchored query to the candidate tree. The native test now also
requests the exact Button control type, and a portable regression in `tests/test_uia_latency.py`
checks candidate inclusion, mapping-only sibling exclusion, and the final exact server answer.

## 2026-11-14 — A filtered read must not invalidate unrelated action targets

The false assumption was that replacing a full snapshot with a selective query could also replace
its target-ID set. After acting on field A with `then query`, field B's previously issued ID failed
as stale even when the control had not changed, forcing another full capture. Scoped answers now
retain bounded action-only ID mappings, and the helper merges element paths while preserving the
full walk's epoch/cursors. A full refresh or revocation resets them; every retained action target
still needs live runtime/path identity and consent validation. Server and helper regressions in
`tests/test_screen_latency.py` and `tests/test_uia_latency.py` cover the two-field sequence.

## 2026-11-14 — Reply budgets include timing metadata

The false assumption when combining CDP replies with phase timings was that bounding a result
before the outer timing wrapper also bounded the final reply. A diagnostic just under 4 KiB
could overflow after timings were attached. The outer wrapper now applies the shared CDP bound
once, retaining only allowlisted timing fields when truncation is required. The near-limit and
large-Unicode action regression in `tests/test_screen_eval.py` checks both size and timings.

## 2026-11-14 — CDP frame boundaries

Iframe navigation/removal is an observed page change, not replacement of the top-level
document. Resetting the page epoch for every frame event clears unrelated element IDs and
aborts input on pages with ad/analytics iframes. Only main-frame navigation (a frame without
`parentId`) and `DOM.documentUpdated` reset the epoch. Regressions must exercise child-frame
events during mouse input and popup selection. A main navigation after a link's mouse
release is a completed invoke with a navigation marker; it must never override revocation
or justify continuing input in the replacement document.

## 2026-11-14 — Tab and native-input state must describe the selected page

Removing visibility-based detach fixed covered windows but left old tabs advancing the
active page's change counter. Detach the former page on selection changes and scope its
callback to the selected target; background mutations must not break `more` or settling.
Home/End on a closed native select commits intermediate choices. Plan from the live current
option, prefer an open picker and one Enter commit, cancel an unresponsive picker before
fallback, and report trusted change counts. Stop input across document replacement.
Linux gates skip real Windows UIA assertions: read the native tests and fixtures too. A
restored foreground round trip still reports `foreground_changed=true` even when its
outer before/after HWNDs match. Shared assertion coverage now protects that contract on
Linux as well. Regressions: `tests/test_cdp_active_select.py`; Windows source audit in
`docs/screen-helper.md`.

## 2026-11-14 — Chrome AX exposure and visibility are separate facts

The false assumptions were that full AX trees contain only exposed nodes and that the
active tab must report visible. Ignored AX nodes include hidden/unrendered content and
must be removed before chunking, with exposed children reparented. Windows occlusion can
make every tab in a covered HWND report hidden: a unique HWND title match identifies its
active tab; visibility only breaks duplicate-title ties. Approval belongs in a background
connection started by sharing, so a person considering Chrome's prompt cannot stall reads.
Native select setters emit synthetic events, so select now plans without changing the DOM
and drives trusted keyboard input instead. Attach replies register ownership before waking
the caller; late replies after revoke/cancel are detached. Bounded result previews must
also bound their metadata, otherwise trimming the preview cannot ever satisfy the budget. Regressions:
`tests/test_cdp_revision.py`, `tests/test_cdp.py`, `tests/test_cdp_commands.py`.

## 2026-11-14 — Initial helper state belongs in the hello envelope

The false assumption was that every helper consumer skips unsolicited messages before
reading a request's response. Adding Chrome status immediately after hello shifted that
response boundary and stranded test peers. Initial Chrome state now travels inside hello;
only subsequent connection transitions are pushed. Keep the first-request error, preview,
share and disconnect checks in `tests/test_screen_helper.py` as protocol regressions.
Audit metadata also needs defaults in internal exchanges used with legacy test principals;
authenticated route calls still supply the actual calling line and process.

## 2026-11-14 — Dropdown options need not be children of the ComboBox

The false assumptions were that a granted HWND subtree contains every dropdown popup,
that options are children of their opener, and that a successful pattern call proves a
state change. Live Chrome exposed a sibling List while ExpandCollapse still reported
Collapsed; other providers can use owned top-level windows. Snapshot scope now includes
only visible same-process owner-chain popups, named selection searches nearby/new Lists,
and action results compare pattern state and separately report discovered options.
Rooted post-action reads retain the root. UIA's IsEnabled can also disagree with a usable
web link: retain ARIA/ancestor evidence and require an explicit, person-informed force
request to try the pattern and its accessible default action. Regressions:
`tests/test_uia_dropdown.py`, `tests/test_uia_disabled.py`.

The same-process restriction belongs to appended popups, not hosted content inside the
granted HWND. Persistent UIA subscriptions must remain on granted/popup roots, with
popup registration changes deferred from WinEvent callbacks to the message loop; an
unfiltered desktop subscription is not a cheap substitute. Selection cleanup must not
replace the result after Select has already run, or mask an earlier refusal. Hosted
subtree, popup-root lifecycle and failed-collapse regressions cover these boundaries.

## 2026-11-14 — Line grants must cover the work delegated below them

The false assumption was that sharing with a line meant excluding its sublines. A task
implementer then received a 403 for a window shared with its project. Window grants now
flow down live parent links, with inherited notices, attach briefings and MCP capability
flags using the same scope. Ancestors, siblings and unrelated lines cannot use the grant;
archiving a subline preserves its parent’s consent. Seeing ancestor names must not widen
operational access: Docker workload scopes explicitly exclude ancestors. Plain-tree regressions:
`tests/test_window_grant_subtree.py`.

## 2026-11-14 — A failed worktree add can leave a locked registration

The false assumption was that an unsuccessful `git worktree add` creates nothing and
that `worktree prune` clears every missing checkout. Git's transient `initializing`
lock can survive an interrupted checkout; prune skips locked entries, and removal
requires two force flags. Failed adds now undo their own registration, newly created
branch and partial directory, including the repository whose add failed. Retirement
removes its own locked worktrees; archive and startup recovery remove only missing
managed registrations with the exact `initializing` reason and no live line owner.
Other lock reasons and external paths are preserved. Real Git regressions:
`tests/test_worktree_recovery.py`.

## 2026-11-13 — Rotation is not staffing

The false assumption was that restarting an existing process for context hygiene must
revalidate its staffing traits. A changed or ambiguous preset then blocked rotation of a
person-attached process. Rotation preserves the attachment and validates its command and
working directory without granting a new role; agent-initiated resumes still enforce the
staffing gate. Tests: `tests/test_compaction_rotation.py`, `tests/test_helper_resume_roles.py`.

## 2026-11-13 — A banner that loads after the list cannot rescue a broken list

The false assumption was that the restart banner reaches every tab. Its live event is sent once, at
filing, and a tab connecting later fetched it only after the line list parsed. A pulled checkout
served the 2.117 bundle to a 2.116 server whose `captain_mode: "manager_tree"` rows the new schema
rejected, so the whole rail went empty and the restart that would migrate those rows never showed.
The hello on both wires now carries `restart_request` (an older server without it gets one fetch),
server-owned enums on `ConversationSchema` read unknown values as absent, and one unreadable row
drops only itself. Tests: `frontend/src/state/hello-pending.test.ts`,
`frontend/src/lib/conversation-contracts.test.ts`, `tests/test_polling_maintenance_events.py`.

## Matching a message's text does not prove the message was pasted

The false assumption was that a pending message whose whole digest line appears in the kept
session's later records has been delivered. A message is not delimited in a paste: the line
`[captain]: @worker rebase onto main` is also the opening line of an earlier, longer message
by the same speaker, so the short one was credited as held, left out of the resume, and the
cursor moved past it and past the next (integration review of #507, the second finding on the
same feature after the bound that dropped unseen messages). Tightening the pattern only moves
the ambiguity. The resume skip is switched off (`resume_replay.CREDIT_KEPT_SESSION`), so
every pending message is replayed as before; it returns when a paste is proven by its marker
recorded with the ids it carried. Proof of delivery must come from an identifier partyline
wrote, never from what the content looks like. Tests: `tests/test_resume_unseen.py`.

## Object existence does not protect a pruned checkout's only copy

The false assumption was that cat-file success proved durable preservation.
Staged-only blobs and detached commits become unreachable when worktree metadata
is pruned, and GC can delete them after cleanup removes the checkout. Compare
against ref reachability once per owning repository per sweep; put present but
unreachable blobs into the recovery tree without copying their bytes. Fixtures
expire reflogs and run real GC, then restore staged and detached content from
recovery refs. Tests: `tests/test_storage_review_round2.py`.

## A per-worktree discard choice must not accept its ancestor

The false assumption was that containment alone scoped Remove anyway to a
person's choice. An arbitrary parent path could waive ignored-data protection
for every child. Validate exact paths against candidates already kept with that
action before allowing containment for their own nested worktrees. Tests refuse
unlisted candidates and ancestor scopes, and remove one chosen entry while its
sibling remains. Tests: `tests/test_storage_review_round2.py`.

## Remember the tree's dependencies, not every ref in its repository

The false assumption was that recording all owner refs was a useful conservative
invalidation key. Every unrelated merge or fetch retried every kept tree, just
before the restart that should skip it. Record directory and HEAD/index inputs
and only the tree's own branch value, reading loose or packed refs without Git.
A merge, simulated fetch and ref packing now cause zero size or Git inspection
calls for an unchanged kept tree; its own branch update still causes a retry.
Tests: `tests/test_storage_review_round2.py`.

## Checkout bytes may differ from the committed representation

The false assumption was that raw blob equality recognizes all committed
content. CRLF and LFS-style clean filters have different stored representations.
Also compare non-writing normalized hashes with reachable objects, in one bulk
Git command. If neither representation is durable, save the original bytes raw.
Real CRLF and portable LFS-style filter fixtures prove committed large content
is skipped while unique CRLF/binary bytes are recovered unchanged.
Tests: `tests/test_storage_review_round2.py`.


## A pruned linked checkout still has an owning object store

The false assumption was that a valid nested-worktree fixture also covered a
`.git` link whose metadata had been pruned. Validate the surviving owner, hash
blobs there by content (not filename), and recover missing or unreachable content
there. Presence alone is insufficient; a surviving ref must reach skipped blobs.
A renamed committed megabyte fixture proves none of it enters the outer repo.
Raw missing blobs are written without clean filters, preserving CRLF and unique
bytes exactly; access-time updates during hashing are not content changes.
Tests: `tests/test_storage_residuals.py`.

## Excluding an ignored directory can make Git add fail

The false assumption was that an exclusion pathspec could safely name any
unreadable subtree. Git rejects exclusions naming ignored directories too.
Stage explicit NUL-delimited readable file paths in private indexes instead;
keep denied subtrees and report the inspection failure, not Git's ignore advice.
Tests: `tests/test_storage_residuals.py`.

## Git may still enter an excluded orphan directory

The false assumption was that `git add --force -A` with exclusions would save
the readable part of a plain folder without entering its unreadable directories.
Enumerate safe files first, preserve those, and delete only the inspected part.
Portable denials and real POSIX permissions prove partial cleanup happens once.
Tests: `tests/test_storage_residuals.py`.

## Ignored is not the same as disposable

The false assumption was that every ignored file was a recreatable cache.
Greg approved keeping noncache ignored data on 2026-11-12. One documented
component-pattern constant now limits cache deletion. Report other ignored paths
and bytes, and require a person's per-worktree Remove anyway choice to waive
only that guard. Tests: `tests/test_storage_residuals.py`, `StorageCleanup.test.ts`.

## A conservative keep must remember what could change it

The false assumption was that only failed deletions deserved retry suppression.
Independent repositories and ignored data incurred Git work and two full size
walks at each start. Persist directory and Git metadata evidence and stat that
on subsequent starts; retry after evidence changes or a manual request. Partial
removals still require manual retry. Tests also reopen the temporary database and
assert zero Git inspections and zero size calls on the unchanged second start.
Tests: `tests/test_storage_residuals.py`, `tests/test_storage_cleanup_review.py`.

## A fenced captain cannot remove the server's fence mount

The false assumption was that an empty merged orphan needed manual `rm` before
retirement. The CLI may see an undeletable empty node_modules mount while the
server can remove it. Verify the surviving branch is merged, leave previews
read-only, and let the server remove the empty orphan during retirement. Never
recommend fenced shell removal as recovery. Tests: `tests/test_retirement_residuals.py`.

## Repeatedly splitting a shrinking buffer copies it repeatedly

The false assumption was that bounded reads also bounded parsing cost.
`pending.split(b'\0', 1)` copied the remainder for every streamed filename.
Split once per chunk and carry only the final incomplete name; recovery-space
accounting still includes every complete name across chunk boundaries.
Tests: `tests/test_storage_recovery_stream.py`.


## A cursor keyed by the waiting task makes a fresh task a busy loop

The false assumption was that `await changes.wait()` blocks until the next change. `Changes`
keeps one cursor per waiting task, and a task it has never seen starts at zero, so it returns
at once whenever anything was ever notified. The memory and Docker event loops wait with
`asyncio.create_task(events.wait())` and make a new task after each wake, so after the first
write to `attachments`, `conversations` or `conversation_write_grants`, or the first file
event on the Docker socket path, they never blocked again: each turn ran a
thread-pool job (reading every live process's cgroup, querying grants under the database
lock). On the live host that was 42% of a core on the event loop, about 9% on each of twelve
pool threads and 29,000 context switches a second, forever, from the 2026-11-11 commits that
replaced polling with events. The tests used hand-written signals instead of the real
subscription, so they could not see it. A database subscription and a file watch now own
their cursor (`Subscription.wait`, `FileEvents.wait`), whichever task waits. An event
primitive must be tested through the calling pattern its consumers use, and "no timers"
does not prove "no spinning": count the work done after one event and then silence.
Tests: `tests/test_wait_cursors.py`.

## A watch that comes back has missed what happened while it was down

The false assumption was that re-registering a starved watch restores the owner's view.
It restores future events only: whatever was written while the watch was down was never
reported. Most readers read on every wake and so caught up by accident. The OpenCode v2
watcher reads only when the notification count moved by more than its own terminal wakes,
and the wake that restores a watch is usually terminal output, so a turn end written in
the blind spell stayed unread until the store was next written (integration review of
#500). `Changes.notify` now counts one extra notification when a retry registers a
starved watch again. A recovery path owes its owner one "look again", not silence.
Tests: `tests/test_watch_exhaustion.py`, `tests/test_opencode_v2_adapter.py`.

## Free-space guards must estimate new writes, not existing durable content

The false assumption was that all non-ignored files required room for another
copy, and every cleanup needed a fixed recovery reserve. That stranded clean,
merged checkouts on full disks and charged already committed blobs again. Stream
only modified and untracked paths; staged and committed blobs are already in
Git. Deleted paths contribute no new content. When the estimate is zero, skip
both the free-space check and its reserve, including for empty plain folders.
Regressions remove a clean merged checkout, a checkout with 4 MiB of committed
content, and a deletion-only orphan with 2,100 paths at one byte reported free.
Nonempty parent rmdir failures also stay separate from denied-entry counts;
a parent that became nonempty still prevents moving the checkout away.

## Partial cleanup is not a fresh retirement on every startup

The false assumption was that a retained checkout could safely be snapshotted
again on every sweep. Permission failures left tracked deletions, producing more
recovery refs for damage caused by the previous cleanup itself. Record partial
removals in the database and suppress automatic retries until Clean up now.
Actual POSIX permission and portable denial fixtures verify stable recovery refs
across two sweeps and successful removal after repair. Transient mirror timeouts
and changed refs remain retryable; removed paths' records are pruned.

## Copy helpers can erase the evidence needed for retry decisions

The false assumption was that a ref-copy PermissionError would reach retry
classification unchanged. copytree wraps nested failures in shutil.Error and
loses their errno. Copy ref files with native read errors intact, refuse symbolic
ref directories conservatively, and verify unreadable refs with actual POSIX
permissions. Otherwise a mirror that cannot be read is retried on every start.

## Diagnostic evidence must be bounded even when deletion is best effort

The false assumption was that reporting every failed unlink was useful. Six
hundred denied cache files generated more than 100 KB of repeated paths across
logs, retained metadata and Settings. Retention now reports a failure count,
directory count, three directory examples and five file examples, capped at
2,400 characters. Expected partial removals log a warning without a traceback.
A many-denial fixture checks the complete report and Settings reason.

## Protected storage summaries must not bury cleanup failures

The false assumption was that one row per protected mirror made the inventory
more informative. Thousands of ordinary line-owned mirrors hid actionable
failures, and manual cleanup sized every one. Keep protected mirrors in counts
grouped by line and reason, separate from retained failure paths. Fixtures verify
one group for 3,000 mirrors, zero Git subprocesses for them, and no byte walks of
protected mirrors in Settings or Clean up now.

## Moving content into recovery is not the same as freeing it

The false assumption was that deleting a checkout reclaimed all of its bytes.
Recovery of incompressible untracked content may grow the surviving object store
by at least that much. Watch each surviving Git directory before any recovery
write and deduct its measured growth, including refs and registration metadata,
from reclaimed source bytes. Fixtures compare actual source and Git-directory sizes. Before creating objects, check
available space using a conservative estimate plus a 16 MiB reserve; stream Git
names rather than accumulating preview evidence, and exclude ignored caches.
Low-space fixtures retain the source without creating recovery objects. The UI
labels the resulting nonnegative quantity as net freed bytes.

## A nested managed path does not identify its Git repository

The false assumption was that everything below a managed worktree belongs to
its outer repository. A second repository's linked products checkout was then
refused as an orphan of the first repository. Cleanup now resolves the registered
linked owner through retirement_nested, checks that owner survives outside the
retiring folder, and recursively recovers/removes inner worktrees first. Fixtures
cover dirty, unmerged second and third repositories under a missing line, while
independent nested clones remain untouched.

## Preview evidence limits are not recovery limits

The false assumption was that cleanup needed the retirement preview's per-file
listing. Its 2,000-file ceiling stranded large orphans, even deletion-only ones.
Cleanup now compares Git trees built with private indexes plus index content
identity, and preserves working/index/HEAD tips in recovery refs. Interactive
preview limits still apply. A 4,200-path fixture reads all 2,100 new files from the
snapshot and deleted originals from its parent; a staged-only fixture protects
index contents even when working files match HEAD.

## One denied entry must not strand removable siblings

The false assumption was that rmtree either succeeds or leaves useful progress.
It stopped at container-owned cache entries, leaving later siblings behind.
Recovery now excludes explicitly uninspectable subtrees, and deletion always
retains those subtrees even if permissions change before removal. Other readable
content is recovered before best-effort removal; failures retain the checkout's
Git link/registration and report offending paths. Fixtures deny both unlink and
scandir without relying on the test user's privileges. Partial reclaimed bytes
are counted, and a denied entry does not stop subsequent candidates.

## A refs overlay is not necessarily a standalone Git directory

The false assumption was that every fence mirror accepted --git-dir directly.
The current refresh_mirror writes refs/logs/packed-refs without HEAD or objects: Git
rejects the missing HEAD even when GIT_OBJECT_DIRECTORY supplies the surviving
store (exit 128 without HEAD, exit 0 with it in the same overlay).
Cleanup reads a temporary repository view with synthetic HEAD, copied refs and
explicit object alternates, then imports mirror-only objects through that view.
The source overlay remains intact until verification. Fixtures cover a real
legacy overlay, private objects, invalid packed refs and warning-only broken
loose refs. Structural read failures retain their reason in the database and
pause automatic retries; state-change and timeout failures remain retryable.
The person's Clean up now action retries paths after repair.

## Ownership metadata must precede Git discovery

The false assumption was that inventorying owning repositories was cheap before
checking mirror ownership. Each legacy attachment repeated repo_root even when
its line already required keeping the mirror. Cleanup now classifies those homes
first, discovers repositories lazily, and coalesces managed checkout paths before discovery. A mixed inventory
regression includes an eligible orphan among retained managed checkouts, so
lazy discovery cannot accidentally reintroduce per-attachment Git calls. On the
same isolated 3,000-mirror fixture, the old code took 3.773 seconds and 3,003 Git
subprocesses; the grouped zero-Git run took 1.343 seconds. The regression
asserts zero subprocesses, not a machine-dependent wall-clock threshold. Settings
and cleanup results list retained mirrors and their reasons without Git probes.

## A kqueue watch of "every transcript" is not free

The false assumption was that watching every file a pattern matches costs only
inotify-style bookkeeping. kqueue holds one descriptor per exact file (a directory
vnode does not report appends to its children), and macOS starts a process with 256.
Every live Claude adapter watched `~/.claude/projects/*/*.jsonl` for its whole life,
so a Mac with a long Claude history held thousands of descriptors per adapter and an
OpenCode v2 captain next to them detached with `[Errno 24] Too many open files`.
Measured with `scripts/measure-watch-descriptors` (100 transcripts in 10 projects:
112 descriptors searching and 116 tailing; 400 in 40: 442 and 446). A watch set
is now bounded by what can still matter: the project directories, the pinned session
and files written since spawn while searching (`ClaudeSession._may_hold_our_token`
is the one rule for both what the search reads and what the watch holds), then only
the claimed file and its directory (6 and 6 whatever the history, 0 after stop).
An append to an old file is reported only to a descriptor already holding it, so the newest 64 older sessions of the attachment's own working directory are held too (a timer cannot stand in for the event), a search that finds nothing re-plans so a newly recent file is held, and one later look follows a wake that found nothing. Older sessions past that set need no descriptor: pasting a wake into the CLI always produces terminal output, `Adapter.changed()` runs for every pty chunk, and each wake rescans by mtime and size, so the token is found on the next chunk (pinned by a test with a terminal-output-only wake). The captain chose this scope over holding every old transcript. Narrowing also frees obsolete watches when the new one does not fit. Codex narrows at claim too. `tests/test_watch_descriptors.py` states the invariant
(a session this activation owns is never missed: pinned, re-exec'd, resumed) and
proves the tail still follows appends, rotation and unlink/recreate.

## Running out of descriptors is not a reason to stop a process

The false assumption was that any failure to register a watch means the process can
no longer be monitored. Descriptor exhaustion (EMFILE/ENFILE) is the host's state, not
the process's: the OpenCode v2 watcher treated it like a bad store path, posted
"monitoring failed" and stopped an attached captain, and the error stuck in the shared
`Changes` so every later wait raised it again. A `FileEvents` given an `exhausted`
hook (every adapter's `file_events`) now reports it once on the line, keeps what it
could register, and retries on the next wake of the shared `Changes`. Only that errno
is tolerated: a permission error, the 4096-entry cap or anything else still stops the
owner. A pass that runs out of descriptors still learns everything wanted and releases the
rest before running once more, so a claim at capacity makes its own room, and a healthy
watch's event retries its starved peers. `tests/test_watch_exhaustion.py` covers both sides.

## Read-only SQLite connections can wake their own watchers

The false assumption was that a read-only connection cannot generate a write
notification. Closing a connection to a live WAL closes its WAL and shared-memory
files, which Linux reports to the watcher; reopening it on every wake made the
reader run continuously. Keep the reader open until its tail ends, check
`data_version` before listing, and allow one delayed look when an event beats its
commit. A Linux regression exercises real FileEvents with a separate WAL writer;
Hermes already keeps its reader open and produced no notifications in the same
control. Close threaded readers under the same lock as reads.

## Lifecycle cleanup must not queue behind the full sweep

The false assumption was that narrowing the runtime lock was sufficient while
all cleaners still shared a sweep lock. Awaited detach and exit cleanup then queued
behind startup's entire inventory and recovery pass, parking executor threads and
delaying shutdown and broadcasts. Serialize only full sweeps. Attachment and line
cleanup bypass that lock and rely on per-candidate rechecks for safe concurrent
removal. A regression blocks a full sweep, limits the executor to two workers, and
finishes detach, twenty exit callbacks and line cleanup before releasing the sweep.
The lock probe fails immediately on regression rather than hanging the test.

## Cleanup inventory must not hold the fleet's ownership lock

The false assumption was that placing a sweep in a thread kept it from delaying
unrelated processes. Holding the shared runtime lock through walks, snapshots and
fetches still blocks every delivery and activation. Measure and preserve outside
that lock; serialize only each candidate's final recheck and deletion. Lifecycle
hooks target their own line, and startup runs the full sweep as a background task
after stale rows settle. Regressions probe the lock during walks and snapshots,
verify the final deletion is locked, and let reattachment finish while housekeeping
is held on a controlled event.

## Resume must claim ownership before publishing connection files

The false assumption was that newly provisioned coordinates proved an attachment
was starting. Until claim_resume changes the row, cleanup correctly sees it as
stopped and can remove both connection and MCP files. Claim first, then provision
and stage startup delivery; preparation failures return the row to exited. A
regression runs cleanup during provisioning and verifies both files survive startup.

## Clean merged worktrees do not need recovery refs

The false assumption was that snapshotting every removed worktree was harmless.
It accumulates permanent recovery refs for content already in the repository's
merged history. Inspect and recheck those checkouts without creating recovery
refs; keep snapshots for dirty or unmerged state. Regressions cover both automatic
and existing cleanup paths, including a missing but merged registration.

## Storage paths are not unique row keys

The false assumption was that every reported storage path appeared once. Aliased
roots or repeated kept reports can produce duplicates. Render the reports without
path uniqueness as a requirement; a component regression supplies duplicate paths.

## Retained storage needs another lifecycle event

The false assumption was that keeping a directory during retirement was enough:
retired lines and old orphans were never revisited, and resumable CLI homes kept
large recreatable caches forever. Stops now reclaim caches without losing session
transcripts, and retirement, purge, startup and a one-click storage action revisit
leftovers. A fixture includes hundreds of retired lines and homes; protected live
and restart-planned attachments retain every file.

## Forced removal must preserve working files as well as commit tips

The false assumption was that anchoring HEAD before forced worktree removal also
saved its dirty files. Both the automatic path and existing removal helper now use
the forced-retirement Git snapshot machinery before deletion. A regression reads
the staged and working file contents from recovery refs while the original folder
still exists, then proves the folder is removed. Nested linked checkouts receive
recovery refs in their surviving owners; independent clones stay with a reason.

## Recovery refs must survive without their mirror objects

The false assumption was that copying a ref, or fetching with the mirror's object
alternates still visible to the destination, proved recovery. The surviving clone
must own the objects too: otherwise Git can decide it already has a mirror-only
object and lose it when the mirror is removed. A regression creates a commit only
inside a bare mirror, removes that mirror, and reads the commit through its new
recovery ref in the real repository. Missing worktree registrations also preserve
detached HEADs before removal; cleanup deregisters only the checkout it removed,
rather than globally pruning other checkouts before their HEADs are preserved.

## Deployment sync must retain the server's extras

The false assumption was that a locked dependency sync preserved installed optional
voice dependencies. Plain sync removes them. Restart and agent instructions now
require the extras used by that server, matching the existing voice documentation.

## Pressure events are not continuous memory gauges

The false assumption was that a pressure notification reports every crossing of
an exact usage threshold. It does not: read gauges on connection or request and
once per native event, and describe warnings as event-driven. Fake PSI, cgroup
counter and Docker streams exercise pushes and warnings without a timer; a live
PSI registration test skips when the host refuses the trigger. Docker lifetime
enforcement needs its own one-shot deadlines when inventory polling goes away.
The false assumption that notifications arrive slowly also permits an unbounded
queue during sustained pressure or container restart storms. Merge pending memory
targets and coalesce daemon refreshes while one is running; a clean Docker stream
EOF gets one immediate re-arm, rather than either permanent silence or a retry loop.

## Resume backlogs must share delivery accounting

The false assumption was that staging a startup prompt advanced delivery immediately.
A wake could paste it again before transcript proof, while older persisted queue IDs
were left behind the new briefing. Register startup IDs as unproved before routing,
merge queued IDs into the ordered briefing, and credit only confirmed IDs. A
coordinator timeout must not cancel the receipt waiter: late transcript proof
releases the cursor and any newer confirmed mail. A write that can be credited
immediately must update that frontier while the same ownership reservation is
held; otherwise a waiting replacement can claim the process between paste and
credit.

## Review checkouts need their own JavaScript dependencies

The false assumption was that Node would find usable dependencies in a fresh review checkout. Its upward search can instead reach the host checkout, where Vite writes are outside the reviewer’s fence. Give each locked package a real local dependency directory, verify installed lock data before linking, and surface installation failures before review. Package writes through those links are refused by the fence. Run fallback installers in a restricted sandbox with lifecycle scripts disabled: package-manager configuration can execute code.

## A reply does not prove an unread message was answered

The false assumption was that a later mention of a sender answered their message.
The recipient may have written it before the wake was proved delivered. Resume
keeps unread addressed mail regardless of later speech; the delivery cursor
already excludes credited mail. A regression covers an unproved paste followed
by a question, and another checks that credited, answered mail stays excluded.

## A native watcher wrapper can still poll and watch too much

Disabling watchfiles' filesystem polling did not disable its timed Rust wait
loop. A recursive nearest-ancestor fallback also expanded a single database
watch into the whole home directory. Use descriptor readiness or native I/O
completion with cancellation, shallow watches, and explicit bounded transcript
layouts. Register each missing path component before scanning it. Tests count
kernel registrations, advance an idle virtual hour without work, and exercise
parent creation and shutdown; a wrapper's option name is not that evidence.

## Event waits keep the consumer's identity

A timeout wrapper can create a new asyncio Task on each wait. Using that Task
as the notification cursor makes an old generation look new every time, turning
an event-driven deadline into a spin. Keep the calling consumer's cursor across
`wait_for`, register filesystem notifications before scanning, and watch the
parent directory so unlink/recreate reopens the transcript. The event regressions
cover a quiet second wait, native watcher failures, and an unlinked inode followed
by a partial replacement. Speech still comes only from structured records.

## Text transcription is not timed narration

The false assumption was that switching the default recognizer to GPT-Transcribe
preserved the walkthrough's segment timestamps. Its JSON and streamed text have
no audio offsets. Walkthrough transcription now keeps native segments when
available, otherwise detects silence boundaries in PCM and transcribes utterances
with bounded concurrency. Preserve those boundaries through message assembly even
when the recognizer omits punctuation. Composer voice input remains one request.
Synthetic-audio, fake-HTTP and full walkthrough flow regressions cover the timing.
Padding can itself push an utterance over the chunk cap. Trim that excess padding
instead of sending a silent sliver, and reserve a transcribable final piece when
speech crosses the cap. Boundary regressions cover both padding and recording EOF.

## Detach requests need an audit trail

An absent HTTP access log does not prove there was no request: self-detach can
kill the calling process before the response is logged. Log the detach request
and its initiator before stopping the process, and log the committed result.
Adapter exit status is logged separately. A legacy open turn mark is consumed on
resume and does not itself detach the new process.

## Screen sharing does not imply microphone recording

The false assumption was that “Share to «line»” and “Record a walkthrough” made
the voice choice clear after combining the composer controls. A plain share
produces on-demand frames and never opens the microphone. The screen menu now
puts “Share screen + record voice” first and labels the other choice “no voice”.
The menu regression checks both labels and their actions; the walkthrough flow
test follows first-time monitor selection through the walkthrough flag, arm,
transcription and finish. Keep the voice distinction visible when renaming these
controls.

## Self-detach ends the requested work

The false assumption was that every stopped process with an open turn needed to
continue it. A self-detach stops the CLI before its end receipt; preserving its
turn mark could prompt a resumed process to repeat a self-detach. The successful
self-detach transaction now consumes that mark, while an external interruption
keeps it. Resume regression tests cover both cases.

## Attachment activation identifiers can be credentials

The false assumption was that `runtime_owner` was safe picker metadata. It is also
the hook URL secret, so exposing it would let a caller forge process hook events.
Window picker requests now keep attachment-to-activation mappings only on the server;
public responses and picker files use explicit field lists. Regression tests scan
picker responses, grant results, device lists and native picker files for both the
field and secret values. The leak was caught in review before the change shipped.

## An open review can change its commit

The false assumption was that another request during review only needed to revive
its reviewer. It can carry a new commit, and accepting a verdict without identifying
that commit can approve stale work. Re-pin the managed checkout and require a
verdict to identify the current commits after a re-pin. The regression is in
`tests/test_orchestrator_repin.py` and the multi-repository review tests.

## A stationary cursor does not establish mouse capture

The false assumption was that a fixed pointer over changing pixels identifies a game
capturing the mouse. Wheel scrolling, typing and video playback produce the same
pattern. Stationary detection now adds a hint while preserving coordinates and markers;
only the helper's explicit captured flag selects the view centre. Regressions in
`tests/test_screen_pointer.py` and the helper transport tests cover both paths.

## Frontend builds and backend verification share the bundle manifest

The false assumption was that rebuilding the frontend and running backend tests were
independent jobs. A Vite build changed `static/build.json` while a test worker held the
previous imported build ID, so the websocket build-ID assertions failed even though
both bundles were valid. Finish one job before starting the other. The existing
`test_websocket_stamps_the_credential_handle_and_ignores_client_senders` assertions
caught the mismatch; the Gates table now makes this sequencing explicit.

## Message limits apply in both directions

The false assumption was that the server's 4 MiB receive limit also bounded messages
sent to the helper. Installed helpers accept only 1,000,000 bytes; base64 expands
reference PNGs, so a permitted reference could close the helper connection. Reference
PNGs are now capped at 700 KiB and the full outgoing envelope is checked before
sending. No-wait serialization tests check both helper and add-on limits. Camera
aspect checks also use the original frame before per-axis resolution clamps.

## Blender property arrays are live views

The false assumption was that saving `getattr(object, "color")` preserves the old
colour for a temporary render override. Blender returns a live `bpy_prop_array`;
assigning a new colour mutates that saved view too. The add-on snapshots array
values before assignment. Its live-array regression and a real Blender overlay
render verify that colours and render settings return to their previous values.
Also, `Render Result.size` can remain zero after a successful render; report overlay
dimensions from the generated image instead. The relay regression keeps Render
Result empty while checking the returned dimensions.

## A nonempty UIA recording can still be incomplete

The false assumption was that a nonempty element list made the hosted Windows
corpus complete. Run 42484211467 was green although all eight common-dialog
snapshots had `truncated:true`. The experiment collector now fails incomplete
recordings, and replay excludes an app with any incomplete read before spending.
Preserve raw recordings.
provider offscreen flags and Value support also do not establish visibility or
writeability, and a predicate used to label success cannot independently validate
that same verifier.

## Overlapping phrases can make a regex stall the event loop

The false assumption was that repeating a small list of silence phrases in a regex
was bounded: overlapping alternatives backtracked exponentially on a legitimate
word after repeated farewells. Walkthrough silence matching now uses bounded phrase
lengths and a linear reachability scan; punctuation and long mixed transcripts are
covered in `tests/test_walkthrough.py`.

## A detector must be releasable before it starts

The false assumption was that MicVAD's destroy method can release a detector returned
with startOnLoad disabled. In vad-web 0.0.31 it first requires initialized audio nodes,
so cancellation before start can throw before releasing the model. The hands-free
adapter owns its Silero model and worklet separately, serializes recurrent inference,
and drains an in-flight frame before releasing the model. Fake-model regressions in
`frontend/src/lib/silero-vad.test.ts` cover pre-start disposal and failed initialization.

## A pending stream callback does not survive a GC pass after the client half-closes

The false assumption was that a `start_unix_server` handler waiting on its reply stays
alive while it is pending. After the client's `write_eof()` the accepted transport leaves
the selector, and the upstream `StreamReaderProtocol` holds its reader only by weakref, so
the handler task, readers and writers form an unrooted cycle. One cyclic GC pass ran
`StreamWriter.__del__`, closed both sockets, and the client read EOF with 0 bytes (CI run
42399105584: `Task was destroyed but it is pending` for `handle()`, then the daemon's
`ConnectionResetError('Connection lost')`). #440 kept the daemon's writers, the wrong side
of the connection. `docker_bridge.serve()` now roots each client writer in a set until its
handler ends, as `docker_relay` does with `relay.clients`. Test: the daemon parks its reply
until `gc.collect()` has run, in `tests/test_docker_bridge.py`.

## Media named in a task can live on an ancestor line

The false assumption was that a process only needs media from lines whose message
history it can read. Task goals can name files on any ancestor, so media fetch and
listing authorize that parent chain separately without opening message history.

## Voice activity detection does not guarantee speech

The false assumption was that a recognizer's voice activity filter makes its text
reliable on silence. Whisper can still emit a stock phrase, so filter uncertain
segments and a small set of whole-take silence phrases across all backends. Fake
payload and model regressions cover both paths and the silent walkthrough.

## A screen request cannot outlive its share

The false assumptions were that a send could not fail after its waiter was
registered, and that a resolved frame still belonged to an active share. Bound
the send and response together, remove waiters on every exit, and on stop cancel
the share's waiters and clear its buffer before yielding. Recheck the exact share
identity after awaiting a frame, before persisting it. Event-driven regressions in
`tests/test_screen_requests.py` cover send failure, cancellation, and stop races.

## Every desktop capture entry point needs its own bounds

The false assumptions were that throttling the share loop also throttled snaps,
that region-picker previews were inherently occasional, and that publishing share
state before an await made its timestamp ready. Gate every frame at one shared
boundary, limit previews by monitor even across reconnects, and initialize all
state before exposing it. Consent metadata is untrusted terminal output: remove
controls, bound its length, print only the four region coordinates, and discard
input while each prompt arms. Decline new requests while consent is pending so a
server cannot replace the question the person is answering.
Certificate verification failures require an explicit diagnostic and exit rather
than ordinary reconnect backoff. Regression coverage is in
`tests/test_screen_helper_review.py`. Helper tests advance an injected clock and
synchronize capture and sends with events; no real-time sleeps, polling or
assertion deadlines may stand in for these synchronization points.

## A preview overlay must measure the image, not a stretched flex item

The false assumption was that an inline preview wrapper kept its image width inside
a flex column. It stretched across the dialog, so the drawn selection did not match
the image coordinates sent to the helper. Size the overlay container to the image
and test the dragged rectangle in a browser; `tests/ui/test_screen_picker.py` guards
the bounds.
## Real timeouts make a test suite spend its time waiting

The false assumption was that a serial suite's roughly eight minutes was mostly test work.
Measured per-test durations showed real startup delays, polling intervals, and detach/stop
timeouts dominating the slowest tests; the same waits still cost wall time when workers run in
parallel. Inject clocks, patch the module that owns the sleep or timeout, and resolve events
directly. CI's parallel runner fails any test over one second unless it has an explicit
workload-related reason in `scripts/test_time_allowlist.py`, so a new real delay cannot quietly
become normal again.

## Approval cannot make a missing grant path writable

The false assumption was that approving a future directory made it writable once
created. The fence only binds or allows existing paths, so approval was a silent
no-op and mkdir still failed. Refuse missing paths when filing or granting, name
the nearest existing ancestor directory, and warn if an older grant is missing
at spawn. Never widen to the parent or create paths automatically. Regression
coverage lives in `tests/test_write_set_requests.py` and `tests/test_fence.py`.

## Attachment teardown does not prove background work ended

The false assumption was that detaching a captain made its attachment temp
directory disposable. A background script survived the original process group's
termination, while handover cleanup deleted its script, log and output directory.
Later absolute redirects failed and the successor could not recover the log
through another session's permission-restricted /proc fd links.

Completion now inventories live descendants and scope members before recording a
confirmation, rejects unacknowledged jobs, and reports acknowledged transfers to
the successor. Configured MCP servers are CLI infrastructure, not background jobs;
matching their exact configured commands avoids routine false-positive transfers.
Inventory runs off-loop before the database lock, and riders use a short cache
that reports unavailable inspection without throwing. Temp reaping checks live
cwd/fd holders; denied reads defer cleanup only for the attachment's saved tree,
scope and tracked pids. An unrelated unreadable process must not pin all temp
directories forever. A durable, line-owned pending-reap manifest
survives attachment deletion; a link under the successor temp directory exposes the
original path. Keeping that path preserves absolute redirects and inherited TMPDIR,
as well as cwd-relative writes. Maintenance retries cleanup after jobs exit.
Regression tests use real short-lived children and temporary databases in
`tests/test_handover_live_jobs.py`.

Detach still sends TERM/KILL to the original process group, rather than stopping
the entire memory scope; a child with a separate session/group can survive.
Changing those semantics needs a separate decision. A line-owned job runner and
resumable side effects are the durable follow-up: acknowledgement and file
retention cannot guarantee completion of a background publish script.

## Terminal output is not all the program's speech

The false assumption was that everything the raw adapter reads from the pty is the
process talking. The tty echoes the digest we type, so every raw reply began with our
own message. Turning ECHO off is not enough: readline and prompt_toolkit re-enable or
redraw it. Record each payload and strip its echoed lines (after a prompt, across
chunks) for a bounded window only, so real output equal to the input is posted. An
echo-only flush must still credit the delivery boundary, or a silent program never
proves delivery. `tests/test_raw_echo.py` covers cat, bash, chunking and expiry.

## A report pointer belongs to one review round

The false assumption was that a delivered task report could deduplicate all later
review requests. After a changes verdict advanced the round, the old report_id
still pointed at an acknowledged, notified report; the next captain review
silently skipped both a fresh report and its wake. Clear report_id in the same
update that advances the round. Preserve it on approval so that retries and
captain approval within a round remain quiet. Reviewer-policy approvals must
also escape stale pointers after changes. `tests/test_orchestrator_rereview.py`
covers acknowledged round-one reports, round-two wakes, duplicate requests,
and approval under both policies.

## A resume claim is input to a turn, not an idle TUI

OpenCode v2's resume check records the claim before answering READY. Treating
that user row as readiness lets the continuation be pasted during the check's
model turn, when the TUI can discard input. Prefer its structured idle record
before opening resumed delivery, but bound the wait to 30 seconds after claim:
a provider can hang or fail without writing idle, and sequential recovery must
continue. The fallback grants neither credit nor an idle receipt. Credit each
wake only when its paste nonce appears in a user
row of the claimed session. An idle TUI can drop a paste without writing any
new record, so retrying only when a new idle row arrives strands that paste
forever. Revisit unproved wakes on idle polls, recheck busy state after the
grace period, and retain the receipt if the durable queue refuses the handoff.
Only unproved receipts warrant a retry task; proven receipts may be retained
while an earlier delivery gap prevents cursor credit.
`tests/test_opencode_v2_resume.py` covers pre-claim wakes, READY without idle,
idle retry, and withholding credit for assistant echoes and unrelated input.
A recorded wake is not proof of continuing progress: the reported incidents
contained wake user rows followed by tool calls, then stalled mid-turn.
Track new and changed transcript rows, including streaming/tool mutations;
rereading an unchanged row is not activity. Permit an explicit v2 implementer
restart after 15 minutes without transcript progress, even if it received work.
An active worker's 409 reports the activity age and points to message_task.

## A posted assignment is not a delivered goal

Assuming successful task creation meant the caller received the result missed
HTTP timeouts: MCP's generic `invalid tool arguments or local file` masks
`OSError`, including timeouts, after server-side effects. Length validation
rejects before HTTP; that generic error is not evidence of a goal-size refusal.
Serialize creation by root, reserve active names, return committed task identities
on staffing/notification failure, and make same-assignment retries reuse them.
Task goals now accept 20,000 characters and report that limit before creation.

Assuming digest construction meant a goal was read also spent its first-wake
rider before transcript claim or a successful paste. A joining worker's pack
contained no goal, so its hello could ask for work while its assignment waited
for the claim and turn-end retry. Include the goal in the joining pack and repeat it in
task digests until transcript claim and the cursor prove the pending assignment.
Then omit the unchanged goal; reset the proof boundary on goal change or restart. Store a child's goal in its initial conversation INSERT, before
awaiting placement or notices, and read goals on task reads (not write replies) from that same column.
A Codex history snapshot also processed turn ends before user-input receipts.
That could flush a held claim retry before crediting the original paste in the
same snapshot. Settle user-input proofs before emitting turn boundaries;
`CodexThreadHistoryTest.test_input_proof_precedes_turn_end_that_flushes_claim_retry`
pins that order and prevents the duplicate paste. A queue flush that pastes
without proof must also restore runtime suppression. A successful repool means
the queue owns only ids still persisted there (or already credited); an idle
repool can already have flushed them without proof. Keep those ids suppressed
until their receipt so a later state check cannot paste the assignment a third
time. Delivery-gate regressions cover both idle and post-hello retry ordering.
A memory-cap approval also restarts idle workers. When there is no interrupted
turn or unread addressed message, the common resume path has no wake to carry
the new rider, so a worker can say READY and remain idle. Queue a private memory
restart continuation before selecting the resume backlog, with current task
state and an instruction appropriate to that state. Rebinding the rider then
sends the full goal on the first actual continuation wake.
`tests/test_task_memory_continuation.py` covers this idle approval ordering.
`tests/test_task_creation_delivery.py` covers lost replies, concurrent creation,
interrupted placement, database reopen, and assignment-before-claim recovery.

## A mention with trailing punctuation has two candidate spellings

The parser offers both the literal handle and its punctuation-stripped form.
Treating the unused spelling as a separate failed mention produced a ghost
notice even after the captain received the message. Suppress that candidate
when its stripped form is known, and test delivery after captain removal and
reattachment as well as the notice.

## A captain successor is not a parallel worker

Treating every non-captain attachment as an implementer blocked captains with
child lines from staffing a handover. Reserve one explicit successor on the
captain’s own line, exclude it from worker counts, and preserve the ordinary
staffing guardrails. Test the full handover and removal recovery.

## Transcript reads can stall the event loop

Assuming line-by-line reads yield to asyncio missed that file reads and JSON
parsing are synchronous, even when their callers are async. A large existing
transcript can monopolize the loop across many adapters. Read bounded batches
of new bytes and parse them in workers; preserve partial records and prove the
thread boundary in a regression test.

## Small synchronous probes can stall the event loop

Assuming a bounded directory walk or a quick Git query is safe in a digest or
restart path missed contention and large trees in production. Run filesystem,
Git and database scans in workers, keep temp summaries stale while refreshing,
and enforce one shared walk budget across all attachment directories. Test the
thread boundary as well as the resulting output.

## Small per-byte replay costs accumulate across terminals

Assuming one fast replay update stayed cheap across many busy attachments
missed event-loop contention. In a synthetic twelve-ring workload, synchronous
truncation delayed message POSTs; skip plain runs in bulk while preserving the
bytewise escape and UTF-8 parser at boundaries. Compare the optimized parser
against the bytewise reference and watch the slow-operation warnings
(`partyline/op_timing.py`) without logging callback arguments, which may
contain secrets.

## Request URLs in logs can carry live credentials

WebSocket authentication puts a JWT in the query string, and Uvicorn logs the
full handshake URL to the journal. The false assumption was that access logs
contain only harmless routing information. Strip query strings from both HTTP
access records and WebSocket handshake records, including rejected handshakes;
Uvicorn emits the latter through its error logger. Regression tests exercise the
configured loggers and preserve unrelated messages.

## A starting task worker is still a restart target

An approved plan can contain an implementer that has not yet claimed a session,
and its adapter may exit or still be starting at shutdown. Treating it as an
ordinary stopped process silently strands the task. Keep active task workers in
the shutdown plan unless explicitly detached; if a session cannot be resumed,
report the worker and the reason. A continuation timeout also needs an actual
live process before it can be called unconfirmed rather than failed.

## A restart plan is not a shutdown snapshot

A process listed at approval may detach or finish before shutdown. Counting every
planned id as an expected return creates false failures. Snapshot the live fleet
at shutdown, retain exclusion reasons, and distinguish shutdown stops from
intentional detachments. Finished tasks are not recovery targets; live raw helpers are.


## A captain waiting to record a verdict is a routing failure, not a review

A captain that had already judged a staffed review's result could not record
that judgment: `review_verdict` answers 403 to everyone but the reviewer of
record, so the only path was to message the reviewer and wait for a process to
repeat a decision already made. The 403 is correct — the verdict is the
reviewer's statement, and a captain silently taking over a staffed review would
make "reviewer approval is acceptance" meaningless. The false assumption was
that protecting the reviewer's verdict required the captain to be voiceless.

The guard keeps both properties: an override verdict requires the explicit
`override=true` flag (an ordinary call keeps the 403), authorizes only the live
lead of the task's root line, refuses when no review is open or the task is
settled, records `overridden_by` on the task row for exactly the life of the
verdict it stored, and tells the superseded reviewer once, privately. The
regressions in `tests/test_orchestrator_override.py` cover both verdicts, the
plain-call refusal, authorization, the state-machine refusals and the audit
field's lifecycle; the review it closes leaves the superseded reviewer's own
verdict a 409, never a silent overwrite.


## Report caps must cut with a budget, not from the end

Slicing a report to `reports.MAX_BODY` from the right assumed the interesting
part survived the cut; a long header, `what` and `location` pushed the
reviewer's findings past it and reports to the captain ended mid-word
(`…before shippin`). `report_text` now builds to the cap with a budget:
the header and the unverified-SHA warning (which now sits before the findings)
stay whole, `what` and then `location` are shortened with a visible ellipsis,
and findings that still cannot fit are cut at a word boundary behind an
explicit `…[truncated; full text via tasks]` marker. `notify_root` trims its
note with the same `clip` helper instead of a blind slice.


## A fenced worktree's host HEAD does not describe its committed files

Retirement assumed an outside `git status` could prove a nested linked worktree
clean. Private line refs leave host HEAD at the start commit while the index and
working files already match the mirror tip, so a captain's direct merge still
looked dirty. Compare both index and working files against the line's mirror tip
with its refs and objects available, then independently prove that tip reachable
from a branch in the surviving owning repository. Include the mirror SHA in preview
evidence. Real temporary repositories in `tests/test_retirement_nested.py` cover
stale staged views after a direct merge, ancestor reachability, unmerged tips,
extra untracked/working/index edits, and a changed tip with an unchanged tree.


## Captain-shared refs are not sibling state to refresh

A launch-time refs mirror made every later host branch look like a sibling value that could be
refreshed, but a captain deliberately publishing a commit to a running task needs that value to
survive the next launch or resume. Keep `refs/partyline/shared/` mirror-owned: resolve the commit
in the real workspace clone, write no branch, HEAD, packed entry or reflog, and skip shared refs
during sibling and packed-ref refreshes. The real object store is already bound into the fenced
Git directory, so no alternates workaround is needed. Treat the source name as data too: reject
leading dashes, whitespace and NUL before Git, and pass `--end-of-options` to `rev-parse`.
`tests/test_orchestrator_share_ref.py` covers immediate visibility through the mirror plus real object binding, launch/resume
preservation (including packed entries), invalid inputs, replacement and authorization.


## Retirement errors must identify the actual filesystem entry

A retirement refusal was blamed on a tracked guide symlink, but the rejected entry
was an ignored nested linked worktree reported by Git as a directory. Inspect the
actual rejected path and kind before changing symlink handling. Retirement evidence
now names unsupported entries and accepts nested linked worktrees only when clean,
attached and backed by a branch in their surviving owning repository. Prune the
owner's worktree registration after removal. Real temporary repository regressions
in `tests/test_retirement_nested.py` cover successful removal and branch survival,
registration cleanup, dirty/detached/missing-branch refusals, and directory/FIFO/socket
diagnostics; the tracked-symlink regressions remain in `tests/test_retirement_safety.py`.


## Upload-only permissions must gate captions at both boundaries

Granting task-to-root uploads assumed media authorization alone would preserve
the refusal of general line writes. Upload captions also become message prose
and reach mention routing. Refuse non-blank captions whenever the target allows
uploads but lacks `write`, in both MCP and the shared files/images handler.
`test_task_upload_destinations_and_other_operations` checks 403 responses,
no persisted message and no mention routing, while captionless root uploads
and existing own-line behavior still work.


## Upload defaults must resolve the active limit at call time

Adding a model-specific upload limit assumed a default argument referencing
`MAX_UPLOAD` would preserve the ordinary uploader's active limit. Python captures
that value when defining the function, so patching the constant no longer bounded
the upload before connecting. Use a `None` default and resolve the constant inside
the call. The existing `test_upload_rejects_oversize_before_connecting` regression
fails with the captured default; the dedicated model boundary test covers the override.

## A detached reviewer still shares the line's refs mirror

Protecting only the launching worktree's HEAD branch assumed every attachment
launched on the line branch. A separate reviewer resumes at a detached SHA but
shares the same conversation mirror: refreshing it silently reset the worker's
branch to the real repository's stale tip, rewrote its reflog, and discarded its
packed entry. The working files and objects survived, hiding the lost ancestry.
Derive the protected line branch from the line's primary managed worktree, pass
it through fence setup, and preserve it alongside the triggering HEAD branch in
all three stores. Use only the conversation's recorded cwd, never an inherited
parent or attachment cwd, and load this context for write-set decisions as well
as process launches. The detached loose/packed/log and packed-only regressions in
`tests/test_mirror_reset.py` fail against the old refresh; the reviewer write-set
regression catches missing branch propagation. All reproductions use scratch repos.

## A resumed transcript can bypass fresh-session bookkeeping

Reporting Claude session identity only while awaiting a new transcript assumed every
activation passed that polling loop. Resumed processes can immediately find their
pinned transcript, leaving `cli_session` empty despite an existing session. Report
identity on both discovery paths with an idempotent helper, and let task restart ask
the adapter whether a durable session exists on disk. The resumed `_run` regression
and the restart-without-`cli_session` regression both fail when their fixes are removed.

## Capability-specific actions must preserve shared controls

Changing stopped raw cards to restart directly also hid edit command because both
buttons shared a listening-only condition. Gate the session-specific action separately
from controls shared by every stopped process. The card regression now requires edit
beside raw restart. Recovery filtering also needs an addressed backlog in its fixture:
an empty backlog passes even when the filter is removed. The strengthened recovery
test fails when that filter is disabled.

## Frontend workers share the attachment's memory budget

Running frontend verification alone was assumed to fit an attachment's 4 GB
budget. Vitest sized its worker pool from host resources and reached an 89%
attachment-budget warning even without the backend suite running. Limit its
fork and thread pools to two workers with `VITEST_MAX_FORKS=2`,
`VITEST_MIN_FORKS=1`, `VITEST_MAX_THREADS=2` and `VITEST_MIN_THREADS=1` when
running `npm run verify` inside an attachment. Keep backend gates and browser
captures serial with frontend verification. The bounded run passed all 491
tests; raising the attachment budget was unnecessary.

## Clean auxiliary checkouts and working snapshots do not cover every Git copy

Forced retirement assumed a clean auxiliary checkout was disposable and `git add -A`
captured all uncommitted bytes. A detached auxiliary HEAD can have commits reachable from no
ref, while the index can hold staged bytes absent from the working tree. Cleanup could lose
both despite a successful working snapshot. Inventory auxiliary HEADs and reachability in the
preview, anchor each pruned HEAD in recovery refs, and capture the real index through a copy
before staging working files in a separate temporary index. Refuse unmerged index stages.
`tests/test_retirement_git_recovery.py` uses real review/scratch commits, changed HEADs,
different binary index/working bytes, an index-only file and a real merge conflict. It checks
durable ref reachability and byte-for-byte read-back, not just that cleanup returned success.

## An image height cap does not guarantee the whole image is visible

The image viewer assumed `max-height: 62dvh` would fit inside an `82dvh`
modal. Header, metadata, gaps and controls consume the rest, and the flex
layout shrank the image stage while the image kept its viewport-based height.
The stage's hidden overflow cropped the portrait card despite a visible header
and a valid image aspect ratio. Give the stage an explicit viewport budget that
reserves room for the surrounding controls, and constrain the image to that
stage. `tests/ui/test_multi_upload_viewer.py` uploads real landscape and portrait
fixtures, checks image and control geometry at desktop and phone sizes, drives
navigation, and compares browser downloads byte-for-byte. The portrait stage
containment assertion fails against the old bundle; checking only the modal
header or image aspect ratio missed this clipping.

## WebSocket authentication does not grant target authority

The terminal WebSocket assumed a valid credential could view and type into
any live attachment. The REST screen and keys routes already required `read`
and `attach` on the target line; the socket bypassed both checks. Apply the
same `allows()` policy before subscribing or sending geometry/snapshot, before
each output payload, and before every PTY write. A read-only viewer sending
input closes with 4403. Expired or revoked credentials close with 4401 so
the human client can refresh its token. Re-resolve credentials and target rows
each time; an idle one-second check also closes revoked sockets. Pin the original line
and live adapter so moving, deleting, or replacing the target ends access.
`tests.test_terminal_authorization` guards unrelated-machine denial without
snapshot disclosure, read-only input denial, legitimate human use, demotion,
revocation (including queued output and idle sockets), and target changes.
The only other registered socket is human-only chat; humans have access to
all lines under the current REST policy. `WebSocketAuditGuardTest` enumerates
the registered routes and fails when that audited set changes. Audit new
WebSocket routes against their corresponding REST target checks, not just
their authentication gate.

## A startup dialog must not hold the instance's ownership lock

On 2026-10-08, appointing the hero-benchmark captain rang a Claude worker
before it had created its transcript. Delivery waited for the worker's
startup gate while holding the database's process-shared runtime lock.
The worker stayed at startup; unrelated captain messages and detach status
updates waited behind it. Stopping that worker released the wait, explaining
the delayed "wakes pending" notice and the captain's stale running card.

The false assumption was that an adapter's delivery wait is always a short
pty write. Startup and briefing retries can wait for a person indefinitely.
Acquire the startup paste reservation first, then the ownership reservation;
keep the startup reservation through the paste so a retry cannot intervene.
Recheck ownership after waiting, and keep transcript receipts responsible for
delivery credit. `tests.test_startup_delivery_lock` covers ordinary mentions,
held wakes and resume continuations, a blocked retry, cancellation, stop,
owner replacement, and delivery to and detachment of another line's captain.
The startup and retry regressions time out with the old reservation order.

## A saved memory budget can exceed the host's backstop

Warnings assumed the saved budget was below the enforced limit. Restoring an
8 GiB budget on an 8 GiB host clamps the backstop to 6 GiB, so warning at 80%
of the budget arrives after the kill point. On Linux, base warning thresholds,
hysteresis and escalation on the smaller of budget and backstop; keep the saved
budget for display and requests. Explain the clamp in both private warning
copies. `tests.test_memory_sampler` checks early delivery before 6 GiB, equality,
and unchanged Windows/macOS thresholds. When no budget increase fits, recovery
advice must omit update examples; `tests.test_memory_incidents` covers it.

## Child exit waits must not use the shared executor

`Popen.wait()` lasts for the whole child lifetime. Putting one wait in asyncio's
default executor per attachment can consume every worker and stall unrelated
thread-backed requests. Reap each child on a dedicated daemon waiter thread;
bound fan-out probes such as per-attachment Git status with a separate capped
executor and a presentation deadline.

## A transcript claim can precede its retry hook

`Adapter.start()` starts the transcript tail before it awaits the running-status
broadcast. A fast tail can claim its transcript while that await is in progress,
before `Presence.watch()` installs `on_transcript_claimed`. The original paste
then keeps its cursor credit held until another message happens to trigger a
retry. When registering the hook, check whether the adapter already claimed and
invoke it once if so. `tests.test_delivery_gate` covers both claim-before-watch
and claim-after-watch orderings.

## Keep the Claude briefing behind its trust dialog

Claude Code wraps bracketed-paste input in `pasted_content`, which can make a
fresh captain or worker briefing look like instructions copied from an
untrusted source. Put the fresh session's role briefing in
`--append-system-prompt`, then send the user-facing briefing through the pty
only after the trust dialog clears. Claude's default system-prompt snapshot
records that addition for later `--resume` launches. Retain the claim marker
and retry the pty briefing until the transcript proves it; later wakes keep
their paste receipts. `tests.test_claude_adapter` covers the system prompt,
trust dialog, retries, and unchanged resume command.

## Resume backlog is not a room-history replay

Explicit resume and restart reattachment used the same unseen-message cursor
as live delivery and handed every sibling post to the resumed process, even
when nobody addressed it. A sibling's ordinary update could therefore look
like a fresh assignment after both processes resumed. Keep resume backlogs to
messages that address the attachment, plus private recovery context and the
restart plan's recorded notice. Keep the mid-turn notice private to the
process that was interrupted. `tests.test_resume_continuation` and
`tests.test_reattach` cover sibling order, greetings, addressed backlog, and
one interrupted process beside one finished process.

Claude records an accepted mid-turn paste as an `attachment` with type
`queued_command`, not as a `user` record. Treating that input as unproved kept
its addressed messages behind `last_seen`, so resume replayed work the model
had already received. Read the queued command's `prompt` as proof, but never
credit `queue-operation/enqueue`, which only means it can still be removed.
Codex rollout input also appears as `response_item` / `message` / `user` with
`input_text` content; retain its later `event_msg/item_completed/UserMessage`
receipt path as well. Only messages that were actually pasted belong in the
unproved set: adding unread addressed messages there suppresses their live
delivery while a prior receipt is pending. `tests.test_jsonl_receipts` and
`tests.test_return_path.DeliveryCursorTest` cover both receipt shapes, replay,
and that held-message delivery case.

## A turn ending may precede useful pty silence

Subagent counters and spinners redraw about once a second. Delay return and
open-goal notices until pty output has been quiet for 10 seconds, with a
20-minute cap so an animated wedge is still reported. The working badge stays
receipt-based; this quiet gate controls notices only and cannot generate speech.

## A silent task implementer is not always a stuck one

The task server read every silent turn as a missing hand-off: one reminder,
then a `stalled` report to the root captain. An implementer waiting on a
ten-minute test run looks exactly like that from the outside — the process is
alive, its CLI sits at the prompt, and nothing is posted because nothing has
finished yet. The report was false, and it interrupted a captain to say so.

Silence is not a verdict, and the server cannot read a process's mind: only the
implementer knows what it waits for. So it says so, in a structured call
(`waiting(reason, seconds)`) that the stall heuristic honours until it runs
out, and the line gets one gentle `waiting, not stalled` note instead of a
stall report. An implementer whose harness turn is still open — a tool call in
flight — is never stalled either. A wait only defers the check: when it runs
out the task owes a hand-off again and gets the same one reminder. The
waiting and the genuinely stalled regressions in `tests/test_orchestrator_stall.py`
both fail against the old behaviour; a chat message saying "still waiting"
waits for nothing.

## An idle task is not a blocked task

`idle` means an implementer's turn ended without queued mail; a stall is a separate stage on
that row, and a declared wait lives in `wait_reason` and `wait_until`. Treating `resume_work`
as a generic captain nudge therefore gave an idle or stalled task a blocked-only 409 with no
way forward. Keep the blocked-only transition for the root captain, but make its refusal name the
status, the `message_task` or `reopen_task` action, and any live wait reason. The implementer, who
cannot call captain tools, resumes an idle or implementing task cleanly instead of hitting a 409.
`tests/test_orchestrator_resume.py` and `tests/test_resume_work_states.py` prove both.

## A refused post to the parent line must say what works

A child's post to its parent or an ancestor line is refused on purpose: up the tree goes through
structured tools or an @mention on the child's own line. The opaque "this credential cannot act on
that line" read as a lost message, so workers reported a 403 as an error. `parent_post_refusal.py`
now names the route for the caller's role (implementer, reviewer, child captain, child worker);
lines with no ancestor relation keep the generic text so their existence never leaks.

## A scope launcher exit code does not identify an OOM

An OpenCode worker twice appeared to exit with SIGTERM while running tests. Its
systemd scope actually recorded `oom-kill` at the 4 GiB limit. The failing test
compared large Three.js objects; formatting the assertion failure exhausted memory.
A boolean identity assertion in a temporary control reported the failure at about
209 MiB instead. Raising the cap would have postponed the same failure.

Retain each attachment's failed scope until the host collects its result, then
release it. A regression drives a real 64 MiB scope to OOM and checks the retained
evidence; fixtures prove that SIGTERM and SIGKILL alone do not establish OOM.
The host persists an incident and wakes the nearest live captain once. Planned
stops stay quiet, and limit changes require a stopped process and an authorized
captain or person.

## A prefilled OpenCode prompt is not a submitted prompt

OpenCode v2.0.18's `--prompt` populated the real TUI but did not create a session
in a live attachment probe. Enter submitted the same text and produced a claimed
user record and an assistant reply. The adapter now presses Enter once after
the claim-bearing prompt appears. Its regression test proves that the visible
prompt alone never opens readiness or speech; only the structured user record can.

## Port adapter state paths as well as terminal operations

A native console does not have a Unix master descriptor. Antigravity's pending
paste retry checked that descriptor and would skip its Enter on Windows; the
regression now exercises a ConPTY-backed adapter. A restricted Windows token
also cannot assume it can read a user-private hook file outside the CLI's state
directory. Grant Grok's own hook file read access and test the complete scope.

## A write-restricted Windows token does not cover parent deletion

The initial candidate used `WRITE_RESTRICTED`, assuming every destructive file
operation would run the restricted SID check. Native tests disproved this:
`FILE_DELETE_CHILD` remained granted on a user-owned directory, and the child
actually deleted a protected file despite a deny entry for its restricted SID.
Use a fully restricted token and explicit read grants. Keep direct deletion and
rename attempts in native acceptance tests; refusing `write_text` is insufficient.

## Windows security bindings and elevated fixtures need native proof

Win32 API names do not imply matching pywin32 methods or constants. Native CI
found missing `AccessCheck`, `AddAce`, and file-access constants that mocks could
not catch. Use the binding's documented methods, or explicit ctypes signatures,
and run real access checks. PyACL's `AddAccessDeniedAceEx` already puts deny entries
before allows. Native fixtures must also grant their ordinary user access: an
elevated runner's administrator-owned temp files are not representative of a
normal user's checkout. Test that restricted children can write their granted
files as well as refusing protected writes, ACL changes, and parent-process access.

## Native ConPTY must replace redirected parent standard handles

The first Windows console implementation assumed the pseudoconsole startup
attribute alone selected the child's standard streams. In native CI the child
instead inherited redirected server streams: only ConPTY's mode escapes reached
the PTY, and Python used a legacy pipe encoding. Set `STARTF_USESTDHANDLES` with
null standard handles so Windows initializes them from the pseudoconsole. The
native fixture checks `isatty()`, Unicode output, input and resize under CI's
redirected parent; mocked process creation cannot prove this boundary.

| DO | DO NOT |
| --- | --- |
| Check machine-verifiable artifact boundaries (deployed build, running pid, claimed transcript) before a restart or a proof | Trust agent memory, a clean checkout, or your own echo as evidence the right thing happened |
| Make guards refuse loudly when they cannot obtain the fact they need | Substitute a plausible default and let the failure go invisible |
| Credit delivery only on structured oracles the subject cannot forge — transcript records, host-owned hooks | Accept input-loop echoes, cursor movement, screen contents, or tool output as proof of ingestion or posting |
| Pair every regression test with a control that fails on the prior behavior | Count a green test as evidence without its failing control |
| Isolate shared scratch paths and environments per run; refuse unsafe overlap | Let concurrent agents capture to shared files or initialize one environment in parallel |
| Enforce documented limits and lifecycle assumptions with executable guards | Leave a prose warning where an assertion belongs |
| Scrub machine paths, hostnames, and captured transcripts before commit; a public repo is public the moment it is written | Trust push-time review, a human spot-check, or a post-merge scan to keep identifiers out of public git history |

Every entry here was a belief an agent acted on that turned out to be wrong, paired with the
evidence that disproved it and the guard that replaced it. Read this file when an incident
feels familiar — most of them rhyme.

## Runtime homes belong only in per-run scratchpads

During MCP client compatibility work, a 516 MB Codex home appeared under
`docs/mcp/isolate`. A contemporaneous report noted SQLite databases, a Unix
socket, and `config.toml`; the directory was later emptied before the audit.
The available record does not identify who created it or establish whether an
auth file was present. It was not found in commits, stashes, or Git objects.

The false assumption was that a private-looking repository subdirectory was a
safe place for a disposable runtime home. Keep runtime homes, sockets, and logs
in a private per-run scratchpad outside the worktree. Never copy a credential
home; if existing authentication is needed, use authorized access in place
without copying it. Commit only sanitized fixtures and evidence.

## The self-learning protocol

When an assumption proves wrong, a test passes for the wrong reason, or tooling produces
misleading evidence:

1. State the observed symptom and the false assumption in the handoff and the relevant code
   comment or documentation.
2. Add a regression test, negative control, or diagnostic assertion that fails against the old
   behavior and proves the new one. A green test without its failing control is incomplete
   evidence.
3. Make the failure actionable: distinguish a real regression from an unstable capture,
   environment failure, timeout, or expected visual delta, and report the exact artifact or
   command that establishes the distinction.
4. If the lesson concerns shared state, concurrency, or scratch files, isolate each run or
   refuse unsafe overlap; never let corruption masquerade as a product failure.
5. Promote a lesson that can recur into the smallest durable guard — code, test, command, or an
   entry in this file — and mention it in the final handoff. Repeated incidents are a signal to
   strengthen the guard rather than rely on agent memory.

## The distilled patterns

- **The recurring root failure is that the code or tool running was not the code being reasoned
  about**: a stale cockpit, an uncommitted adapter, shared scratch paths, a replacement server
  inheriting a different environment. Every authoritative-artifact boundary must be checked by
  the machine before a restart or proof; agent memory and a clean checkout are not enough.
- **A silent fallback re-creates the failure it was written to prevent.** Where a guard cannot
  obtain the fact it needs, it must refuse and say so; substituting a plausible default is how
  three separate outages became invisible rather than loud.
- **Prove the outcome, not just the provenance.** Matching commits and green gates once cleared
  a restart that destroyed the room; no gate had asked whether the resulting server would work.
- **Choose a signal the investigation cannot forge.** When the thing being measured can also
  produce the evidence — a screen, a transcript grep — use a structured oracle it cannot fake.
- When a component documents a limit or lifecycle assumption, the dependent code must reference
  or enforce it. A prose warning with no executable guard is not a completed lesson.

## The case law

These are durable false assumptions from dogfooding, paired with the evidence and guard that
replaced them:

- **Shell variables passed through `systemd-run` would reach the shell unchanged.** On
  2026-09-26, the new boot memory probe failed because systemd expanded `${path}` before
  the shell populated it from `/proc/self/cgroup`. It consequently read the cgroup root's
  missing `memory.max` and suggested a systemd configuration remedy despite a working
  4 GiB scope. Passing `--expand-environment=no` preserves the shell script. The mocked
  boot-probe test now requires that option, and the real fenced-scope test also executes
  the boot probe. On the affected host, the original probe failed with an unset-variable
  warning; the corrected probe read `4294967296` successfully.

- **Every Partyline instance would run as an installed systemd service.** The same
  memory preflight rejected the README's foreground `uv run partyline` startup.
  The entry point now establishes a temporary server scope before importing the
  server, and verifies the kernel cap and effective OOM policy in the child. Existing
  installed services retain their guard. `tests.test_launch` checks that a child
  cannot bypass verification by passing the internal launch flag. Native Windows
  remains a separate terminal, locking, and write-fence port, not a platform-string
  exception to a Linux-only guard.

- **A successful `systemd-run --scope` call meant `MemoryMax` was active.** On 2026-09-26,
  three runs of `./scripts/capped-test` coincided with the Partyline service being OOM-killed
  around 59 GB; the scope command still returned success when issued from inside bubblewrap's
  user namespace, but a process in that scope read `memory.max` as `max`. Checking for the
  executable or a zero command status proved only that a scope was created, not that its memory
  controller setting reached the process. `capped-test` now reads `memory.max` from inside its
  probe scope and verifies inherited `RLIMIT_AS` in a child before it starts tests; attached
  Linux processes verify their own scope limit before bubblewrap starts. Controls in
  `tests.test_process_memory` pin `max` as a rejection, finite caps as accepted, and read the
  effective value from inside a fenced probe.

- **A delayed startup paste necessarily reaches the CLI's input editor.** Claude Code can
  instead be waiting at its folder-trust, login, or update dialog, where a bracketed briefing
  plus Enter selects the dialog's default and exits. Startup prompts hold both the briefing and
  queued wakes, post the dialog name through the existing attention notice/event, and poll only
  until the transcript is claimed or the first turn receipt arrives. On 2026-09-26, loose
  whole-screen phrase matching held a resumed process when ordinary chat text quoted dialog
  wording. Match each dialog from required menu-row patterns on distinct normalized screen
  lines; do not restore generic phrase matching. The negative control in
  `test_guard_requires_the_structural_trust_menu` joins the real fixture into one chat-like
  paragraph and proves it does not trigger, while the same unmodified fixture proves the real
  selectable menu does. The claim/BEGAN polling cutoff is not conditioned on the transcript
  capability: a BEGAN receipt fires for every adapter that reports it, so gating the cutoff on
  `pastes_claim()` left non-transcript adapters polling the screen past that boundary.
  `test_began_receipt_stops_polling_without_transcript_capability` covers this.

- **A live attachment row always has a current-generation adapter.** On 2026-09-25, the person
  resumed one attachment after the 2.12.0 restart while the saved plan still contained that id.
  The automatic runner then collided with the live row's claim and reported a false failure that
  looked like a handle conflict. A second recovery gap left a ghost handle: an unconfirmed plan
  member could have no adapter in the new runtime's `live` map while its durable row still said
  `running`, blocking reuse of the handle. Serialize manual and automatic resume per attachment;
  if a same-id live process wins before or during the automatic claim, count it ready and skip
  it. At plan completion, mark an unconfirmed row exited if no current-generation adapter owns
  it, and keep genuinely live rows active. Keep distinct attachment/name conflicts as failures.
  Show the activation start and a short hashed generation label in diagnostics; the raw runtime
  owner is a hook capability. Controls: `tests.test_reattach` covers the initial liveness check,
  the post-check race, and both live and ghost unconfirmed members;
  `tests.test_attachment_resume` covers refusal text and concurrent resume serialization.

- **One timeout screen observation proved Cursor's linked-worktree startup path was wrong.** A
  2026.09 Cursor attachment showed login and created no transcript, but its actual child argv and
  startup environment were not retained. Fresh PTY probes, including the real adapter beneath
  `.partyline-worktrees/<name>`, later claimed a session and completed a transcript turn with the
  same preset and `--workspace <cwd>`. The diagnosis was therefore unproven, not a reason to
  pre-write an undocumented global trust record. Cursor's no-session timeout now emits bounded,
  terminal-control-stripped, secret-redacted diagnostics of its actual argv, cwd, linked-worktree
  predicate, workspace, trust-record presence, and initial terminal state, then sends TERM with a
  bounded KILL escalation so the normal watcher records an explicit exit. The regression controls pin the diagnostic and its
  lifecycle handoff.

- **A worker will `@mention` whoever asked when it finishes, if the briefing tells it to.** It
  will not, reliably, in any harness: across three days of a three-sub-line project a sub-manager ended
  turns with "status reported routinely to parent" (a `notify:false` report), with plain prose,
  or with `@lead` said on its own line while the lead sat on the parent — a mention that reached
  nobody and left a ⚠ only humans saw. Every stall a person had to break with "hello?" or "all
  chats are idle again" was one of these; a fifteen-minute heartbeat could not fix it because the
  manager still had to notice silence and rarely knew what to do about it. The false assumption
  was that completion is a prose problem. It is a routing problem the server can see: it knows
  who woke a process, when its harness ended the turn, and whether anything it said reached a
  live process. `turn_return.py` rings the requester with the last words when nothing did, and
  `mention_relay.py` lets a manager's mention cross lines as a private copy so "@lead" from a
  sub-manager means something. Control: `tests/test_return_path.py` fails against the old
  behaviour — a silent turn end used to produce no message anywhere. A delivered hand-off also
  covers its line and ancestors from duplicate goal-stall wakes until new activity; an
  undeliverable closing mention leaves the stall wake armed.
- **A process posting through the API and then saying the same thing is two messages.** Codex
  leads used the authenticated helper to `POST /messages` on their own line and then said the
  same words in the terminal; the rollout held each message once, the room twice. The tailed
  twin of a recent API post by the same process is now dropped (`partyline/speech_echo.py`),
  and the briefing says the API is for files, tasks, the goal, and other lines — never a chat
  message to your own line.
- **Every mention is a request.** The first fleet trial of the return path (a root manager,
  two sub-lines with a manager and worker each) finished its goal in four minutes, but the
  rooms filled with `↩` notices about turns nobody had asked for: a manager's status line
  "@a and @b: files are present" and its assignment "@sub have @worker build it" rang every
  name in them, and each rung process that ended its turn quietly then bounced back. The false
  assumption was that a wake and a request are the same thing. Now only the leading run of
  mentions names who is owed an answer, a turn that says nothing owes nothing, and words said
  before the wake are not this turn's answer (`tests/test_return_path.py`, addressee tests).

- **An explicitly allowlisted `data-*` attribute survives when DOMPurify's broad data-attribute
  switch is off.** With `ALLOW_DATA_ATTR: false`, the math and language markers disappeared even
  though both names were present in `ALLOWED_ATTR`, silently disabling every lazy enhancer. Keep
  DOMPurify's data-attribute handling enabled, then remove every marker except the two
  renderer-owned names in the post-sanitize hook. Regression tests must prove both halves: known
  markers survive and arbitrary `data-*` attributes do not.
- **A pixel-identical fixture set proved every migrated state kept its CSS contract.** The
  Tailwind migration dropped `white-space: pre-wrap` from system messages, but all 24 visual
  states stayed byte-identical because the fixture's only system notice was one line. Real update
  and reattachment notices are multiline, so they would collapse in production. Preserve
  state-wide inherited declarations explicitly, add a focused contract test for states the visual
  fixture does not exercise, and treat screenshot parity as evidence about captured fixtures—not
  unobserved reachable states.
- **An absolute URL the server built was fetchable as written.** The first file posted through
  a reverse proxy after v0.46.0 handed every process a media URL whose scheme was `http` because
  uvicorn only honours `X-Forwarded-Proto` from addresses it is told to trust, and its default is
  the loopback alone. The proxy answered `301` to the https origin, and `curl` without `-L`
  wrote the seventeen-byte redirect notice to disk *under the requested filename* — a fetch that
  reports success, produces a file, and contains nothing. An agent nearly analysed the redirect
  body as if it were the audio it named. Two guards, because either alone still fails: the server
  now trusts a configured proxy (`PARTYLINE_FORWARDED_ALLOW_IPS`) so the URL it emits is the one
  that answers, and the briefing tells every process to pass `-L` and to check the size of what
  it saved. The shape to remember: **a successful transfer is not a successful fetch** — HTTP's
  failure modes include handing you a different, valid, tiny document.
- **A squash merge preserved a PR's commit types.** Twice in one night (#81, then #83) a
  mixed-type branch — a real `fix` commit riding with `docs` commits — was squashed under a
  `docs:` title, so `version-policy` saw a version transition owned by no `feat`/`fix` commit
  and correctly turned `main` red; a `chore:` *downgrade* attempted as a repair (#82) is equally
  illegal, and there is no legal way to re-own a version once its transition commit is gone —
  the skipped number simply stays untagged. The guard is structural: squash merging is disabled
  on the repository, so a mixed-type PR must land as a merge commit (the policy ignores merge
  subjects and reads the real commits) and the same accident cannot recur by memory alone.
- **A 90-second readiness timeout proved a resume failed.** Codex documents that a resumed rollout
  may appear many minutes later; timed-out but live adapters now remain attached and are reported as
  *settling*, while an explicit `False` readiness result remains a failure.
- **A build-id reload kept every tab's state current.** A Python-only restart left stale messages and
  LEDs; a successful wire re-handshake now re-fetches the current line detail and merges messages.
- **A fixed scratch path two agents can write was safe to share.** Concurrent visual checks corrupted
  captures and invented differences; any such tool is worse than no tool until each run stages
  privately and refuses overlap with a lock. We also reported contaminated output before checking
  whether the result was plausible; conflicting or surprising evidence must be investigated first.
- **Two independent `uv` checks were safe to run in parallel in one worktree.** Concurrent
  environment setup raced while removing a package directory under the shared `.venv`, so the test
  process never started even though the other check passed. Run commands that initialize a shared
  worktree environment sequentially, or give each run its own worktree/environment.
- **A green test named “does not block the sequence” proved the timeout behavior.** It passed while
  the old path killed the process; a negative control now asserts the timed-out adapter stays live,
  and cross-process tests exercise the real failure mode.
- **A cursor, screen, or raw transcript grep proved continuation receipt.** The cursor recorded
  intent, the screen was transient, and investigation tool traffic forged transcript matches; the
  authoritative oracle is a per-restart nonce in a structured `user_message` record. When the thing
  being measured can also produce the evidence, choose a signal the investigation cannot forge.
- **A replacement server owning a live PTY meant the retiring server could no longer affect it.**
  Uvicorn releases the listening port before lifespan teardown finishes, so the new server resumed
  an attachment and reported it ready before the old server's later `stop()` callback rewrote the
  shared row to `detached`. Every adapter activation now claims a unique runtime owner; lifecycle
  state, delivery cursors, CLI sessions, and adapter-originated messages are conditional on that
  owner, so callbacks from an older generation are rejected rather than broadcast as current state.
  A cross-process reservation also spans owner validation through each PTY write: a read-side owner
  check alone leaves a check-to-effect race in which replacement can occur before delivery.
- **Creating a delayed supervisor meant a restart was armed.** One `nohup` process was reaped, then
  a listed systemd timer fired shell whose nested quoting corrupted its own PID-generation check;
  both left the plan unclaimed while the old server ran for hours. Restart logic is now a tested
  Python executable, `cockpit arm` verifies the durable timer and exact command after scheduling,
  failed units remain inspectable, and a plan still at attempt zero after five minutes is an
  actionable failure rather than an indefinitely pending intention.
- **A replacement server launched by systemd inherited the outgoing server's environment.** The
  transient unit had systemd's minimal `PATH`, so the new server bound the port successfully but
  could not find any user-installed adapter CLI; all four resumptions failed while the server still
  looked healthy. The restart executable now snapshots `/proc/<pid>/environ` from the exact old
  generation before signalling it and passes that mapping to `execve`. If the snapshot cannot be
  read, the trigger refuses before `SIGTERM` rather than falling back to the environment that caused
  the outage.
- **Preserving the environment did not preserve the server's command line.** Once bind settings
  gained CLI precedence, the restart executable's `execve(server, [server], env)` silently dropped
  `--host`, `--port`, and future flags; the replacement could come back on a different address while
  appearing healthy. The trigger now snapshots `/proc/<pid>/cmdline`, carries the arguments after
  the console-script path, and refuses if that authoritative source is unreadable. A working-
  directory config has the same lifecycle boundary: cockpit restarts chdir to the cockpit clone, so
  durable settings belong in an explicit `--config` path or the user config directory.

- **A verified trigger meant a verified restart.** Restart #6 was cleared unanimously on evidence
  that was entirely about *provenance* — matching commits, an exact ordered `systemd` argv, an
  identical adapter store, 297 plus 58 passing tests — and every one of those facts was true. The
  restart still destroyed the room. The replacement server was launched by `systemd`, inherited its
  minimal default environment, and so had no `~/.local/bin` on `PATH`; all four reattachments failed
  with `No such file or directory: 'claude'`, and the broken server went on holding the port, so a
  human starting a fresh one by hand was still served by the broken one. **A process is not defined
  by its executable alone: its environment is part of what gets deployed, and a new parent means a
  new environment.** The replacement is now launched with the outgoing generation's environment,
  snapshotted from `/proc/<pid>/environ` *before* the signal, because afterwards it is gone.
  The wider lesson is that no clearance gate asked whether the resulting server would *work* —
  only whether the right code would start. Prove the outcome, not just the provenance.
- **A fast-forwarded tree is an installed environment.** Deploy of v0.32.0 advanced the
  cockpit clone to `fc0c6db` and the restart timer fired on schedule. The replacement
  died in three seconds: `ModuleNotFoundError: No module named 'PIL'`. The lockfile
  named Pillow; the cockpit `.venv` did not have it. `uv run` later synced and bound
  the port — that listener is a manual shell child, not the timer. `deploy` now
  `uv sync --locked`s the cockpit venv, and the restart executable refuses *before*
  `SIGTERM` unless that interpreter loads *this* cockpit's `partyline` (path and
  version). A green `import partyline.server` that resolved the workbench via an
  editable `.pth` is the same failure wearing a passing grade. ``check`` also
  reads live ``/api/version`` against the cockpit tree so a healthy-but-stale
  server cannot hide; ``arm`` skips that gate because restart is the remedy.
- **An `exited` database row meant the process was no longer live locally.** A clean Codex exit
  updated durable status but left its adapter in `runtime.live`; `/api/running` omitted it while
  `/resume` rejected it as “already live.” Owner-matched terminal status callbacks now remove the
  process-local adapter, and the regression control proves an exited attachment can resume again.
- **A delivered mention meant the process could answer.** Newer Codex builds moved speech from
  `agent_message` events to `item_completed` items; the tail spoke only the old dialect, so two
  agents received every ping and posted nothing for hours — and their silence read as choice, not
  breakage. Adapter tests now pin each vendor vocabulary, and a joined process that never lands its
  hello on the line is a defect to investigate before assigning it work: attachment status proves a
  process can hear, only a round-trip post proves it can speak.
- **A rendered prompt meant the TUI accepted input.** A resumed Muse reached `input_ready`, drew
  its prompt, consumed keystrokes, and discarded them; a fresh attach had “worked” only because the
  briefing rode argv, so pty input had never been exercised, and a liveness probe was mistaken for
  an input proof. Input validation must exercise the real pty delivery path and read the durable
  session-log record as its oracle; rendering and staying alive prove neither. When only one
  instance misbehaves, compare kernel-level evidence (`/proc` thread wait channels) between the
  broken and a working instance before theorizing about protocol.
- **`.nullable()` covered a field the wire might omit.** `broadcast()` serializes with
  `exclude_none=True` while REST spells the same absence `null`, so the first live event for a
  fresh attachment failed strict parse and stopped the tab with “protocol mismatch” — and a hard
  refresh masked it by re-reading state through the REST dialect. Shared schemas now read omitted
  and null as the same fact, with tests pinning both spellings; a schema at a dual-serialized
  boundary must accept every dialect that boundary actually produces.
- **Advancing the cockpit meant a git pull.** The coordinator twice advised manual
  `git pull` + Ctrl-C restarts while `scripts.cockpit check/deploy/plan/arm` existed, was
  documented, and did the fast-forward itself — and a deploy that is not promptly followed by a
  restart leaves new tabs reload-looping against the old server. `docs/restart.md` is the only
  deploy path; read it before giving restart instructions rather than reconstructing the procedure
  from memory of the last manual recovery.

When a component documents a limit or lifecycle assumption, the dependent code must reference or
enforce it. A prose warning that has no executable guard is not a completed lesson.
- **A shared workbench checkout was safe because each agent had its own branch.** The
  coordinator ran `git checkout -b` in the checkout another agent was actively editing, yanking
  HEAD off that agent's feature branch mid-work; a later `git add -A` then committed the other
  agent's half-written module onto the coordinator's branch, where it failed the coordinator's
  own CI. Branches do not partition a working tree: one checkout has one HEAD, one index, one
  set of files. An agent entering a checkout it does not currently own must do its own work in
  a `git worktree`, stage by explicit path rather than `-A`, and leave HEAD where it found it.
- **A verdict on a PR described whichever head the reviewer happened to fetch.** Reviewers twice
  reached opposite conclusions because a mutable branch advanced while their drives were in
  progress; neither verdict identified an immutable artifact, so the coordinator could not tell
  which code was actually clear. Every adversarial review now uses its own throwaway worktree
  pinned to the assigned commit SHA. The verdict cites that SHA and every command actually run;
  a replacement SHA requires an explicit delta or full re-drive rather than inheriting approval.
- **An unknown slash command would fail closed.** OpenCode 1.18.21 fuzzy-matched `/compact` to
  `/review`; an unverified or stale context-management string can execute a different action
  rather than no-op. Adapter `compact_paste` values are therefore exact live-probed bytes with
  the observed CLI version recorded beside them, and must be re-probed after `update_command`.
  Unsupported CLIs omit the field entirely; manifest fixtures pin both the verified inclusions
  and the omissions.
- **An append-only transcript stays append-only across every lifecycle path.** Grok's fresh
  session appended correctly, but `grok --resume` atomically replaced `chat_history.jsonl`
  (`inode 5567721 → 5567734`). An ordinal tail counts assistant records before spawn and the
  `os.replace` regression proves it follows the replacement without replaying history. That
  ordinal counts every assistant record, including filtered narration: a saved position must use
  a unit that does not move when relay policy changes.
- **A manifest capability is a product claim, not a parser property.** Grok's fixture tests and
  `--resume` probe proved that the CLI reused context, but only a real detach/resume room showed
  the resumed jack silently swallowed every reply. A capability such as `resume = true` must be
  exercised through its user-visible affordance before release; otherwise the UI promises a path
  the adapter has never completed end to end.
- **A held file handle is not a subscription to a path.** After Grok rewrote its transcript, the
  tail kept polling the old unlinked inode: the jack remained `running` and alive but could never
  post again. Grok's tail now checks every empty read for inode replacement or truncate-in-place,
  then reopens the path; the live codeword proof confirms the post-resume reply reaches the room.
- **An ordinal watermark cannot survive a history rewrite.** Grok compaction atomically replaced
  a live `chat_history.jsonl` with a shorter file (152 assistant records collapsed to 41, the
  older ones moved under `compaction/`). The tail reopened the new inode correctly, but the
  replay watermark was an ordinal counted against the *previous* file, so every post-compaction
  reply was skipped as "already relayed" while the jack stayed `running` — the CLI was receiving
  and answering, and only peeking at its terminal revealed the speech. The watermark is now
  re-anchored on every replacement by aligning fingerprints of the records already seen with the
  start of the replacement file, with regressions for a retained-tail compaction and a full
  rewrite. A position that must survive a rewrite has to live in the records, not in their count.
- **Dead code can contain an unwired guard.** Grok's private decoder rejected non-object JSON, but
  production never called it; deleting that helper exposed a crash on `[]`, strings, numbers, or
  `null`. Removing unreachable code must include checking what it knew. The live shared JSONL
  tailer now rejects non-object records, with regressions for every observed shape.
- **A coverage report describes the last coverage artifact, not necessarily the last intended
  run.** An interrupted `coverage run` left partial data behind, and a later standalone report
  confidently measured that partial run at 84%. Keep collection and reporting chained in one
  command (after `coverage erase` when a run was interrupted), so the report cannot silently
  describe a different execution than the one being handed off.
- **Patching `asyncio.sleep` to a non-yielding mock removes a loop's only suspension point and
  turns a poll into a spin.** A `claude` transcript-tail test patched `asyncio.sleep` with
  `AsyncMock()` to avoid waiting 30s; the tail's `while alive(): await sleep(1)` lost its
  suspension point, so the loop spun without yielding, never processed coverage flush, and timed
  out the suite. Replacing the mock with a counted `alive()` stub that exits after one iteration
  and a yielding `sleep` (`await orig_sleep(0)`) restores the suspension point. The same pattern
  applies to any async poll — if you mock the sleep, keep a `yield` or bound the loop.
- **Patching `asyncio.sleep` on the adapter module stops a tail that no longer lives there.** On
  2026-08-19 a presence-stack split moved the Grok wait into `tail.py`. Tests still patched
  `partyline.adapters.bundled.grok.adapter.asyncio.sleep`; the loop never yielded. Combined with
  `test_a_transcript_that_never_settles_is_refused_out_loud`'s `keep_growing()` writer, that
  filled ~31 GB twice and OOM-killed WSL. The tail now waits only on `adapter._poll`. A source
  scan fails if `tail.py`/`resume.py` call `asyncio.sleep`, and a regression fails if a stop
  patch on `_poll` never runs. Do not "repro" this by running `tests.test_grok_adapter` uncapped
  on the dogfood VM.
- **A frontend-only deploy was safe without a restart.** `partyline/static/` is served by a
  `StaticFiles` mount that reads from disk per request, but the build id was captured once at
  import into `FRONTEND_BUILD`. After `cockpit deploy` swapped the bundle under a running server,
  the browser was served the *new* JavaScript while `/api/version` and the wire hello kept
  announcing the *old* id, so the client's reload guard reloaded, fetched the new bundle, saw the
  same mismatch, and looped forever. The tell was dismissed at the time: the version badge still
  read `v0.28.0` after a `v0.29.0` deploy, called cosmetic when it was the same stale constant.
  `current_frontend_build()` now re-reads the manifest so the served bundle and the announced id
  come from one source, falling back to the last good id if the manifest goes unreadable
  mid-run. Anything a `StaticFiles` mount serves is deploy-live; anything captured at import is
  not, and mixing the two in one decision is what loops.
- **A guard that passes its own control can still be aimed at the wrong door.** Grok's resume
  watermark survived four rounds of controls and still failed on a fifth dogfood restart. The
  early guards were individually true — settle before counting, refuse an empty count, treat the
  first replacement as a restore — but they all preserved the same false premise: an ordinal in
  a CLI-owned file could represent what Partyline had delivered. The final restore placed 39
  never-delivered mute-window messages before an already-delivered tail. Carrying the ordinal
  skipped part of that backlog and reposted the tail. Two independent reads of the captured
  artifact found that 19 of 21 apparent duplicate bodies occurred exactly once in the transcript;
  the CLI had not duplicated or re-serialized them. Sequence alignment then showed only 20
  already-delivered occurrences: the twenty-first body match was a legitimate new repetition from
  the mute window. Partyline had moved its own watermark backwards, and body matching had overstated
  the replay while measuring it. Body deduplication was therefore also the wrong repair: repeated
  `Idle.` and clearance messages were legitimate separate occurrences. The durable boundary is
  now Partyline's ordered message
  history, scoped to the one resume flush. A unique suffix of delivered bodies anchors the restored
  transcript, occurrence-aware sequence alignment suppresses only matched records, and unmatched
  records remain backlog. An ambiguous anchor is refused out loud and the existing file is skipped,
  while later speech still flows — refusal cannot become another permanent mute. The old settling
  guards remain as narrower protections, but the structural lesson is sharper: **persist and align
  the fact the product needs; do not repeatedly infer it from a mutable proxy.**
- **Chat delivery order is not transcript order when a resume flushes backlog.** Grok first relayed
  one old post-compact record on three consecutive restarts, then a later restore classified 171
  historical records as new and flooded the line. Those old agent bodies contained live mentions,
  so the replay also assigned obsolete work and woke other jacks. The false assumption was that
  appending a late relay to Partyline's ordered body history marked its early transcript occurrence
  as delivered; sequence alignment correctly could not move that body backwards across hundreds of
  later replies. Resume relays now bind the posted message to the raw transcript fingerprint outside
  normal speech order. If compaction re-serializes the record, an occurrence-aware body fallback
  heals the unmatched marker; that fallback is hatch-only because identical content is not a general
  speech identity. A hatch also refuses more than 10 records, or more than 25% of a transcript with
  at least 20 assistant records, and tails only later appends. Allowed hatch speech is posted through
  a route-inert path so historical mentions remain visible without becoming current instructions.
  Upgrade recovery recognizes the old structured notices. Persist identity and order separately,
  bound recovery volume, and never route recovered history as live intent.
- **A guard is only as good as the question its control asks.** One night produced four
  distinct instances of the same shape, each caught by a different pair of eyes and none by
  the author. A probe test that mocked the subprocess's exit code verified the parsing of an
  outcome and never the command that produced it, so a probe that had stopped importing
  `partyline.server` stayed green. A control retyped from memory omitted the blank line
  GitHub actually emits, so the fix it proved did not match the artifact it was written for.
  A test whose fixture held one conversation could not see a snapshot that leaked every
  conversation, and one holding a single jack could not see a badge lighting the wrong card.
  A test calling a method that had become `async` passed while executing no production code
  at all. The rules that survive: **the control's input should be captured, not authored**;
  **a probe needs one real-interpreter control, because mocking the result skips the
  invocation**; **if the code partitions by X, the fixture needs two Xs**; and when a sync
  method becomes async, run the suite once with `-W error::RuntimeWarning` — an un-awaited
  coroutine is a green test that ran nothing.
- **Refusing to do the wrong thing is not the same as doing the right thing.** A watermark
  guard was written to stop a resumed process replaying its whole history into the room. It
  worked: it refused a re-anchor it could not verify and held its position. The transcript
  then settled shorter than the held ordinal, so no future record could ever clear it, and
  the process went silent for hours — alive, receiving mentions, producing replies visible
  only in its own terminal. From the line, "replays everything" and "says nothing" are the
  same failure: a participant you cannot trust. Every refusal path needs a bound and a way
  back; holding a position is right, holding it forever is a mute. And prove the recovery
  with **two beats** — silence proves nothing, so require the process to speak *and* to
  answer a mention before calling it fixed.
- **The deployed build is the only thing whose behaviour counts.** Four rounds of reasoning
  about a file lost to one deterministic control run against the shipped adapter. The same
  night, a browser regression measured a stale bundle, a cockpit deploy fast-forwarded source
  without installing its dependencies, and configuration bound at import before `.env` was
  merged. Reason about source; verify against the artifact that actually runs.
- **A runaway test should cost one command, not one machine.** Twice a Python test process has
  grown without bound — `coverage` to 19 GB (2026-08-14), `unittest` to 30.6 GB and then
  31.0 GB (2026-08-19) — and both times the first symptom anyone saw was the VM disappearing:
  the OOM killer took the cockpit, every attached CLI, and finally systemd's boot, which then
  reboot-looped until a human ran `wsl --shutdown`. Neither cause was exotic. The second was a
  poll whose `asyncio.sleep` had been patched in the module it used to live in, after the tail
  was split into its own file, plus a test writer appending a line on every `sleep(0)` — this
  same file's oldest lesson, reappearing because a *refactor* moved the patch target rather
  than because anyone wrote a new mistake. The durable guard is not another review rule: it is
  `./scripts/capped-test`, which runs the suite under a kernel memory cap so the runaway dies
  in seconds and the machine survives to show you the failure. **When a hang can take the
  host, the bound belongs in the runner, not in the reviewer's attention.** Corollary for
  refactors: moving a function to a new module moves every patch target aimed at it, and a
  test that patches the old location still passes — it just no longer patches anything.
- **Speech that shares a Grok record with ``tool_calls`` is not "progress narration".** The
  grok adapter dropped any assistant record that had a `tool_calls` array, on the belief
  that Grok only put throwaway status there. Live session `060f33b4` (2026-08-19) put the
  required one-line ack on that same record; peek showed it on the pty, the room never
  got it, and only a later tools-free reply posted. Empty tool-call records stay silent;
  non-empty content is speech. The control is the captured ack plus tools, which must
  round-trip through `assistant_text`.
- **Matching a hook's config key is not matching the payload it POSTs.** Grok registers
  `Stop` / `UserPromptSubmit` (Claude-shaped file keys) but stdin `hookEventName` is
  snake_case (`stop`, `user_prompt_submit` — grok's own docs). The adapter filter
  canonicalized the name to decide whether to POST, then forwarded the original JSON;
  the server looked up the raw string in a PascalCase map and returned None. Grok
  badges therefore stayed `working…` after every wake, including HOLD. The control is
  `turn_boundary({"hookEventName": "stop"}) == "ended"`; PascalCase remains the other
  dialect. Grok also fires `StopFailure` / `StopCancelled` *instead of* `Stop` when a
  turn errors or is interrupted — those must be endings too, or a cancelled turn
  never clears.
- **A quiet timer is not a turn signal.** The badge labelled a receipt adapter
  `stalled?` after ten minutes of silence (`STALLED_SECONDS`). Grok's thinking
  turns are legitimately silent for longer than that; peek showed it still
  working. An open receipt turn is the server's word — age may not contradict
  it. The control is a 700-second-old `completion: "receipt"` entry that must
  still render `working…`, not `stalled?`. `none` adapters still decay look
  without dropping the working label.
- **An unrecognized hook event is not "not a turn boundary".** Grok's `stop`
  POSTed, `turn_boundary` returned None, and the badge stayed lit. Folding
  dialects inside a Pydantic model, and 422ing anything that does not fold,
  is the guard: the next unseen name is a loud failure plus a fixture row,
  not a silent `working…`.
- **Bytes written into the pty are not input the TUI accepted.** Presence arms
  `working…` when a wake digest is pasted, and receipt adapters clear it only
  when the harness reports the turn ended — so when an idle antigravity TUI
  held a pasted wake unsubmitted (six minutes, until a stray Enter through the
  peek panel), there was no turn and no receipt: the badge stayed lit while the
  model sat idle, and the delivered messages were gone as far as the server's
  cursor was concerned. The docs already warned that *resumed* TUIs eat pastes
  during startup; this proved an idle one can eat one too. The guard lives in
  the adapter, which is the layer that can see both sides: after every
  `deliver()`, watch the claimed transcript for the digest as a real
  `USER_INPUT` (whitespace-normalized — the TUI may reflow a long paste),
  nudge, re-paste, then post a system notice instead of failing silently.
  The control: paste a digest, feed no USER_INPUT, and the test must
  see the resends and the loud give-up. Two refinements earned in production.
  First, the watchdog's clock measures paste→transcript-record, and the record
  lags the paste by 30-70s on a long conversation even when the TUI took it
  at once — a give-up threshold inside that latency fires on healthy turns
  and sends humans to peek at a CLI that is provably fine; retuning the
  numbers only moves the failure. The durable answer is the operator's own
  rule, now enforced in code: **no timer may guess another process's state.**
  Verification acts only on transcript evidence — a `USER_INPUT` containing
  the digest proves delivery, and a `USER_INPUT` that does not contain it
  *proves* the paste was skipped (the CLI submitted different input after
  ours), which triggers an evidence-driven re-send. After two such re-sends,
  a third proof persists that exact batch's message ids for the next real
  turn end instead of dropping it or rewinding `last_seen`. The persisted ids
  survive restart; an ordered, deduplicated replay cannot accidentally pull in
  later unmentioned chatter. Second, notices are globally capped, and a
  verified wake resets the cap, so a pathological CLI cannot farm them.
  Third, two structural
  channels shrink the residue the evidence rule cannot see (an eaten paste
  with no later transcript activity): the pinned `--log-file` records every
  accepted submission at *submit* time (`HandleUserInput called with text:`,
  Go-quoted — unescape before containment judges), so it judges minutes
  before the transcript can; and the pty screen model already knows what the
  composer shows, so the paste→Enter race is removed by gating the Enter on
  the digest's tail echoing, and a stuck wake is flushed by a bare Enter on
  the next delivery — only when the screen proves the stuck text is ours.
  What remains undetectable without a clock — an eaten paste followed by
  total silence — is a wedged process, not a skipped one, and hang detection
  is exactly what the no-timer rule refuses. Silence asserts nothing.
- **An aborted turn could leave presence busy.** An OpenCode attachment showed `working…`
  while the CLI sat idle. A turn aborted with Esc writes an assistant row that
  never completes, the `ENDED` receipt (which required `completed IS NOT NULL`)
  never fired, and presence's open-turn count — incremented per `BEGAN` — never
  returned to zero, wedging every clean turn after the aborted one. The false
  assumption was that each `BEGAN` receipt represented a separate span of
  work. Presence tracks a single busy span per attachment. Adapters can end
  an unterminated turn when the source signals it was superseded, clearing
  the badge without waiting for the next wake. The sequence `began, began, ended`
  must end idle, and an unfinished OpenCode row
  followed by any later row must emit exactly one supersession `ENDED`.
- **A new SQLite turn can start while an earlier turn is still running.** Codex
  steering turns can overlap the outer turn. Treating a new row as proof that
  the outer turn ended cleared the working badge early and dropped the later
  receipt needed for compaction rotation. Keep each observed status and report
  `ENDED` when the last active turn finishes. Read compaction items and turn
  statuses in one snapshot and deliver compaction callbacks before turn-end receipts.
  See `tests/test_codex_thread_history.py`.
- **“Follow every message” did not mean “start a turn for every speaker.”** On a busy LAN line,
  short process acknowledgements repeatedly found the follower idle, so each `standing by` or
  one-line finding opened a fresh model turn. Mid-turn coalescing was correct and never had a
  chance to help; the false assumption was that the same trigger policy was appropriate for
  human requests and agent chatter. Hybrid follow now consults the same presence instance as the
  jack badge: an unmentioned human message wakes an idle follower, while unmentioned agent speech
  only joins an already-open cycle and otherwise stays behind the durable cursor. The next human
  wake, direct mention, or real `ENDED` flushes one digest with a synthetic “here's what you
  missed” label; the label exists only in pty delivery, never as rewritten room history. The
  control proves three distinct states: idle agent chatter neither pastes nor advances
  `last_seen`; an idle human wake carries that gap once; working agent and human chatter hold and
  flush together at `ENDED`. The flush deliberately opens the next CLI turn — one turn per cycle,
  not one turn per line message — and no timer invents a boundary.
- **A successful pty write is not a successful CLI submission.** On the LAN, Grok accepted the
  bracketed-paste bytes for `@grok approved!` while an earlier turn was open, so partyline advanced
  `last_seen`; the text was absent from `chat_history.jsonl` and from the CLI queue until the old
  turn ended. The false assumption was that `send_keys` returning meant the TUI had ingested the
  wake. Grok now leaves the cursor behind, suppresses an identical re-paste, and credits only a
  matching `type=user` transcript record with a newer `prompt_index`. Multiple writes may be
  pending. A later cumulative receipt proves a swallowed predecessor was covered only when its ids
  are a superset; disjoint batches still cannot jump the cursor. The owner-gated callback rejects
  stale activations, and missing ordinals refuse to guess rather than converting terminal echo,
  hooks, or time into evidence.
- **A per-line "still on track" reset made the escape hatch unreachable.** Cursor rewrote its
  transcript tail in place (the trailing `turn_ended` position became the next turn's user
  record), so every poll cycle re-matched a long stable prefix and then mismatched. The inline
  counter reset fired on each matched prefix line — added to stop spurious hatch notices — so the
  fruitless-resync counter oscillated between 0 and 1 forever: a permanent mute with no notice,
  no receipts, and an idle badge (the grok46 incident). Partial progress is not proof of health;
  only re-matching the FULL delivered watermark resets the counter now, so a sustained mismatch
  reaches the positional hatch in bounded polls. The regression fixture is the live capture from
  the incident, not a synthetic shape. Found via an await-chain dump of the wedged task; the same
  hunt exposed that adapter tasks held in `_tasks` die silently (strong refs suppress the
  unretrieved-exception warning) — they now log their own deaths.
- **Assistant `text` beside a tool call was user-facing speech.** Cursor's JSONL uses ordinary
  assistant text blocks for internal progress narration and places them beside `tool_use`; the
  actual answer follows in a later text-only record. Treating every text block as speech flooded
  the room with play-by-play such as “Checking how to post…”, and a synthetic expectation had
  encoded that leak as correct. Cursor now suppresses text from records containing `tool_use` or
  `tool_call` while preserving text-only answers. The negative control is the live sanitized
  transcript fixture: its tool-associated line must not post, while its later answer must.
- **A transcript sentinel was not a stable final position, and a user record was not a live-start
  signal.** Cursor now stores canonical state in SQLite and re-renders its JSONL by inserting the
  completed turn before one byte-identical trailing `turn_ended`; it writes the user, assistant,
  and sentinel records together only when the turn ends. Treating the delivered sentinel as an
  immutable prefix caused a positional-hatch notice on every reply, while waiting for the user
  record left the badge idle for the whole turn. Cursor's tailer now recognizes the exact
  prefix-minus-sentinel plus semantic-sentinel shape and shrinks only that delivered boundary;
  delivery emits the conservative BEGAN receipt, and the transcript still owns ENDED. Fixture
  controls require the semantic tail, prove speech exactly once, and keep genuinely unknown
  rewrites on the bounded three-strike hatch.
- **Three different render snapshots were not three failures.** Cursor re-renders its JSONL
  through several newline-complete, in-place states. The resync escape budget accumulated across
  those changing states, so an ordinary turn-start reached the positional hatch; that hatch
  credited records the tailer had never parsed, including the user receipt and leading assistant
  acknowledgment. The false assumption was that every unsuccessful read described the same
  failed rewrite. A strike sequence is now keyed to the complete snapshot: progress restarts the
  budget, while one stable unknown state still escapes after three reads. The regression changes
  the snapshot three times, proves no hatch, then holds it steady and proves the hatch remains
  reachable.
- **A CLI's input-loop log line proved a wake was ingested.** Two `@gemini-flash` mentions pasted
  into antigravity mid-turn vanished: agy's `HandleUserInput called with text:` logged both at the
  second they were sent, but the transcript gained no `USER_INPUT` record — agy accepts mid-turn
  submissions and silently drops them, and the adapter's settlement judge credited the echo as
  proof of ingestion, advanced nothing back, and left no retry. The false assumption was that
  acceptance at the input loop equals ingestion by the agent; an echo of our own paste is evidence
  the subject produces about itself (`docs/lessons.md`: choose a signal it cannot forge). The
  settlement contract now grades channels: a log echo may only settle a wake pasted while the CLI
  was idle, a wake pasted mid-turn is settled only by a transcript `USER_INPUT` containing the
  digest, and turn end is the last court — unproven wakes repool for idle redelivery after a grace
  that lets a queued ingestion land first (`wakes.py`; regression tests pin echo-no-credit,
  hold-not-resend, turn-end-repool, and grace-preempts-duplicate). The same hole is structural in
  every pty adapter: delivery is proven only as far as the paste, so any CLI that ignores
  keystrokes mid-turn loses the mention silently.
- **A transcript claim proved every paste that came before it.** OpenCode booted its TUI for about
  twelve seconds; Partyline pasted the briefing and queued wakes before the composer could accept
  them. The session claim later proved only which SQLite transcript belonged to this activation,
  but `credit_unclaimed` advanced the cursor across every earlier paste anyway. The fix keeps
  OpenCode unready until its session and briefing `user` part are both in SQLite, waits to paste
  wakes until then, and matches each later digest against its own user part before credit. A wake
  without that record stays pending and is re-pooled after the turn ends. Shared claim handling
  immediately retries released pre-claim ids when the adapter becomes ready, while credit still
  waits for each paste's proof; controls in
  `tests/test_delivery_gate.py` and `OpenCodeAdapterTest` pin both boundaries.
- **Tool output was a send.** An agent echoing its chat replies through shell commands watched
  its own transcript feed light up and believed the room heard it; partyline relays only
  completed assistant-text parts from the harness store, so every heredoc "send" silently went
  nowhere — while genuinely addressed processes sat un-woken and the agent built a two-hour
  debugging case on messages nobody ever received (the "sol is unreachable" hunt, 2026-08-24).
  The false assumption: my echo is evidence of delivery — the same assumption as the antigravity
  input-loop echo above, on a different subject. Guard: a send is proven by a message id on the
  line or a reply from its target, never by the local transcript; harness-relayed agents write
  chat speech as assistant prose, not as shell output.
- **A missing transcript was a verdict, not a delay.** The claude adapter pins the CLI session id
  so it can tail `<attachment-id>.jsonl`, waited 45s for that file, then posted a notice and
  returned. On 2026-08-24 `claude update` ran at attach; the CLI self-updated and re-execed itself
  with a normalized argv that dropped the pin, opening a randomly-named session instead. The file
  the adapter watched never existed, so the adapter ended while the process it was attached to ran
  on perfectly: opus stayed live, mentionable, and cursor-advancing for 42 minutes while nothing it
  said could reach the line, and the one message that mentioned it was pasted into that window,
  credited, and never seen. Two false assumptions: that the process partyline spawns is the process
  that runs, and that a CLI which has not spoken in 45s never will. The adapter now adopts an
  unpinned session that names our cwd and opened after we spawned (`_find_transcript`, guarded by
  `_PINNED`/`_CLAIMED` so neighbours cannot swap transcripts), and the 45s mark warns once and keeps
  watching for as long as the process is alive. Guard: an adapter's silence about a live process is
  never a reason to stop listening to it — and readiness that is declared but not enforced lets
  deliveries flow to an attachment that can never answer. The related persisted-speech analysis is
  [Claude relay gap](claude-relay-gap.md). Adversarial review then found two ways
  the first fix was still wrong, both of them the same mistake in miniature — trusting a file's
  existence instead of its evidence. Ordering candidates by recency let two same-directory
  attachments adopt each other's sessions, with claim order deciding identity; ownership is now
  partitioned by spawn time, so each attachment may only claim a session opened between its own
  spawn and the next attachment's. And on a resume the pinned file always exists — it is the
  session being resumed — so a dropped pin left the adapter tailing a file nobody writes: mute,
  and worse, reported ready. A pinned file now counts only if something has written it since we
  spawned. Then review broke the spawn-time scheme a second time, and the second break was the
  useful one: a self-updating CLI opens its session *late* — possibly after an attachment that
  started after it — so session order is not spawn order, and the attachment needing recovery most
  is the one a spawn window excludes. The mtime allowance was unsound for a plainer reason: mtime
  and `spawned_at` are the same host clock, so a grace period only let the previous process's last
  write vouch for the new one. Timing was the wrong family of discriminator entirely. Sessions are
  now claimed by content: the adapter matches a transcript against what it typed into its own pty
  — the briefing, or for a resumed attachment its first wake — which nothing else writes, so
  concurrent starts pair 1:1 by construction and scan order cannot change the answer. The house
  rule it belongs to is already written here twice: choose a signal the subject cannot forge, and
  locate by structured content rather than by inference. Matching on the *text* of a wake was still
  not enough — an `@all` puts the identical digest in every pty, so two resumed attachments matched
  each other's transcripts and scan order picked the winner. Content only identifies when the
  content is unique to the claimant, so each attachment now pastes a token naming itself and claims
  the session that recorded it. That in turn deleted the discovery lock, which had grown a hazard
  of its own: held across an unbounded wait, one CLI stuck on a login prompt gagged every Claude
  attached after it. Identity is stated, not inferred, and once it is stated nothing needs
  serializing. One last turn of the same screw: the first token was the attachment id, which is
  stable across resumes, so the stale session left behind by a dropped pin still carried it —
  rejected as the pinned candidate by mtime, then readmitted by the broad sweep and adopted by the
  very search meant to replace it. The token is now per-activation, a fresh nonce each run, and the
  rejected pinned path is excluded from the sweep as well. The pattern across all five rounds is
  one mistake wearing different clothes: identity inferred from something that outlives the thing
  being identified — which is also why the pinned name is no longer trusted on sight for a fresh
  attachment: that rested on attachment ids never being re-activated without a resume, an
  assumption about the rest of the system the adapter cannot enforce. Replacing it with an mtime
  test was the same error one more time — `mtime >= spawned_at` says *someone* wrote the file, not
  that we did, so a previous activation's session touched by its own writer after the new spawn
  passed while carrying the wrong nonce and hid the session carrying the right one. The pinned name
  is now searched first for speed and never for authority: content proof decides everywhere, and
  the mtime fallback survives only for a resumed attachment before its first wake, tried only after
  no token-bearing session was found. And the claim set itself turned out to hold the same defect:
  a claim outlived the CLI that made it, and because the pinned path is named after the attachment
  it is stable across activations — so a re-activation writing its new nonce into that same path
  was skipped forever, muting the exact case the adapter exists to recover. The fix was not a
  liveness registry to release dead claims (that is one more lifetime to get wrong, and two earlier
  rounds had already got it wrong) but to stop consulting claims where proof is available: a claim
  never outranks the token, and it now guards only the one branch that has no content behind it.
   Seven rounds, one shape — every time, identity taken from something that outlives the thing being
   identified. The durable fix remains upstream, in not letting a CLI self-update mid-attach;
   everything downstream of that is recovery.
- **`uidiff check` proves a source refactor is pixel-identical.** A Slice A Tailwind conversion ran
  `uidiff baseline` then `uidiff check`, got "all 20 comparable states look exactly as they did",
  and claimed parity. The check was the committed bundle against itself: `scripts/uishot.py` starts
  a real server and points the browser at `/`, which serves `partyline/static` — the *committed*
  build, not the live source. Nothing had rebuilt it, so the run proved the old UI was identical to
  the old UI, and the actual source change broke the narrow topbar (an `AccountMenu` padding
  specificity quirk flattened into utilities) unseen. The reviewer caught it by rebuilding the
  bundle first, at which point `uidiff` reported the two narrow states honestly. The guard: a parity
  claim is only about the source if the bundle the capture renders was built from it, so `uidiff`
  now refuses to capture when `partyline/static/build.json` does not match a hash of the current
  `frontend/src` (a Python mirror of Vite's `sourceBuildId()`), and the skill brackets the change:
  build + baseline the untouched base, make the change, rebuild, then check. The shape to remember:
  **a proof is only as strong as the artifact the harness actually exercised** — check what the tool
  renders, not what you meant it to render.
- **One successful `os.write` meant a whole pty paste was delivered.** A late-added Grok began
  with `last_seen=0`, so its first mention built a 31 KB history digest. The nonblocking pty write
  could accept only a prefix or raise EAGAIN; Partyline ignored the return count, the transcript
  recorded no new input, and every later mention retried the same poisoned cursor. Two guards are
  required: fresh attachments start after the pre-attach message high-water mark, while traffic
  posted during startup remains unread, and pty writes loop through short writes/backpressure.
  That retry is bounded: an indefinitely stalled reader must not hold the cross-process delivery
  reservation forever. A failed transport keeps the cursor and posts a visible warning instead of
  dropping the sender.
- **Speech without tool calls was an Antigravity turn end.** Antigravity background commands emit
  a structured `GENERIC/RUNNING` task record, an interim speech-only planner response, then a
  structured system completion before model work resumes. Treating that interim speech as `ENDED`
  hid the working badge and falsely repooled mid-turn wakes into a still-busy CLI. The adapter now
  tracks structured background task ids and accepts a speech-only completion only when none remain.


## Attachment refresh transaction locking

The first lifecycle test stalled because the implementation assumed `Db.lock` was reentrant.
It is a plain `threading.Lock`: calling `get_attachment` inside that lock tries to acquire it
again. The capped focused run was stopped; lifecycle transactions now use connection-level
queries while holding the lock. The HTTP lifecycle regression suite exercises those transactions.

| DO | DO NOT |
| --- | --- |
| Use connection-level queries inside an existing DB lock/transaction | Call convenience DB methods that acquire the same non-reentrant lock or commit independently |

## Backend verification observes the frontend manifest

A full backend run overlapped a frontend rebuild. Two handshake tests compared the bundle id
imported at process startup with the newly generated manifest and correctly failed. Backend tests
and frontend bundle generation are not independent: finish the bundle and hold it stable through
the final backend run. No cockpit process was affected.

| DO | DO NOT |
| --- | --- |
| Coordinate a stable frontend bundle before final backend verification | Regenerate the shared build manifest while backend tests are reading it |


## A deleted card can outlive its state broadcast

The review assumed a removal event would be the final event for a stopped attachment. An isolated
interleaving disproved it: attachment presentation paused for its asynchronous git lookup, removal
completed, then the old presentation was broadcast and recreated the card. The regression holds
that lookup while deleting the row; the producer now rechecks existence before broadcasting.

| DO | DO NOT |
| --- | --- |
| Recheck attachment existence after asynchronous presentation work | Broadcast a deleted row just because it existed before the await |


## A spawn transaction starts before adapter.start

The first fresh-start rollback caught only HTTP errors and covered only adapter creation/start.
The independent review injected a hook-URL failure after reservation: the replacement stayed
`starting`, blocking both resume and fresh without a process to detach. Startup now covers setup,
spawn, registration, announcement, and response construction. Regression tests inject setup and
late failures, verify the process stops before its record is forgotten, and preserve the card
when stopping itself fails. Explicit stale-checkpoint limits also prevent accidental full replay.

| DO | DO NOT |
| --- | --- |
| Cover every post-reservation failure and keep uncertain processes tracked | Limit rollback to provider/adapter exceptions or erase a row before its process stops |


## A restart trigger cannot find flags it anchors on the wrong executable

`restart_server` located the outgoing server's flags by searching its command line for the
*replacement's* console-script path. That is the same path only while a service restarts inside
one checkout; the first migration of the LAN instance off the workbench was refused as "could not
read the command line", a message that named the wrong cause. The anchor is now explicit
(`--source-server`), preflighted at arm time against the live pid, and the refusal names the flag.

| DO | DO NOT |
| --- | --- |
| Make the outgoing executable an explicit, preflighted input when it can differ from the replacement | Infer it from the replacement's path and report the mismatch as an unreadable process |

### A generated secret is not a safe command-line argument

The 0.63.0 cockpit restart fired its timer and then refused, before signalling
anything, on bad arguments. The plan's `report_token` came from
`secrets.token_urlsafe`, whose base64url alphabet includes `-`, so roughly one
token in 64 begins with a dash; passed as `--report-token <value>`, the
trigger's own argparse read it as an unknown option. The false assumption was
that a random value is inert as an argument — it is inert as *data*, and every
option value is parsed before it is data.

The joined `--option=value` form fixes tokens already persisted in a plan,
which regenerating them would not, and removes the whole class rather than the
one instance. The control is at both ends: the cockpit schedules the joined
form, and the trigger accepts a dashed token there while still rejecting the
separated one.

| DO | DO NOT |
| --- | --- |
| Pass every option value as `--option=value` when any part of it is generated, user-supplied, or a path | Rely on a value never starting with `-` because it usually does not |

### PTY environment does not prove shell-tool environment

A joining briefing claimed that `PARTYLINE_TOKEN` was available to every tool.
Codex's configured shell environment filtering removed it from nested shell calls,
although Partyline had injected it into the PTY correctly. The regression test now
loads a private per-attachment connection with an empty environment and verifies
that neither its command nor its identity output contains the credential.

| DO | DO NOT |
| --- | --- |
| Provide a Partyline-managed authenticated helper for environment-filtering tool runners | Put a credential literal in the briefing or change a user's CLI preset to bypass filtering |

### Read access must not authorize process control

The hierarchy review found terminal-key delivery guarded by the same read
permission as screen inspection. Reading a line does not authorize answering a
peer process's prompt. The regression now attempts key delivery as an ordinary
participant and requires refusal before any PTY write.

| DO | DO NOT |
| --- | --- |
| Authorize mutations by their effect, including globally keyed claim deletion and terminal input | Reuse a read permission just because the route also looks up an attachment |

### A returned cursor is a promise about a connection someone else is using

`Db._exec` took the lock, executed, committed, released the lock, and returned
the live `sqlite3.Cursor`. Callers then fetched their rows — outside the lock,
against a connection another thread had already begun executing on. The false
assumption was that a statement is finished when `execute` returns; it is
finished when its rows have been read.

It did not fail as an exception where the mistake was. A reader came back with
a conversation row whose every column was `None`, so `parent_id` was missing
(HTTP 400), the line looked absent (404), or `allows()` computed against nulls
(403) — three different status codes from one defect, which is what made it
read as flaky tests rather than a bug. Occasionally it did raise, as
`InterfaceError: bad parameter or other API misuse`, from a `get_conversation`
several frames from anything to do with the write.

The control is a load test, not a unit test, because a single-threaded caller
can never see it: six readers and four writers against one `Db` produced 12
corrupted reads and an `InterfaceError` on the old code, and zero of either
once `_exec` materialized its rows under the lock.

| DO | DO NOT |
| --- | --- |
| Drain a cursor before releasing the lock that made it safe, and hand back values | Return a live cursor, or any handle into shared state, from behind a lock |
| Identify "no result set" with `cursor.description is None` | Catch fetch errors to mean "no rows" — that turns a corrupt read into an empty one |


## A transcript record is a summary, not the message

Grok's structured transcript is evidence *about* an input, not a copy of it.
Past roughly 150 KB it stores a head/tail preview with the middle elided and a
pointer to `prompts/prompt_<ordinal>.txt`, appended after the closing
`</user_query>` tag. Wake receipts compared that preview against the pasted
digest, so a wake that arrived perfectly could never be credited — and the
trailing pointer also defeated envelope unwrapping, which requires the tag at
both ends.

Three explanations came before the right one — plan timing, seed ordering, and
an unreachable adapter — because every observable said the delivery had worked:
the paste succeeded, a new record arrived after the boundary, and the prompt
file held the digest byte for byte. The diagnostic that ended it logged the
*fingerprint of the string the matcher actually compared*, which matched
neither the digest nor the digest in its envelope. That third value was the
whole answer.

Reading the pointed-at file is the fix, but a receipt decides delivery, so the
path is computed from the transcript being tailed plus the record's own
ordinal, and the record must name exactly that file. Nothing from the record is
ever joined onto a directory, so traversal is unreachable rather than filtered.

| DO | DO NOT |
| --- | --- |
| Log the fingerprint of the exact string a comparison used, not of what you believe it used | Assume the parsed value equals the artifact on disk because both describe one event |
| Derive an authorized path from state you control, then require the untrusted input to match it | Dereference a path a vendor's transcript hands you, however well it is sanitized |
| Let an unresolvable receipt leave the wake outstanding | Relax matching to absorb a representation you have not explained |


## A guard named for a risk is not the same as the risk

`require_loopback` exists because starting and stopping a pty belongs to the
host that owns it. It was also applied to `DELETE /api/attachments/<id>/record`,
which deletes a row whose process has already exited. From the LAN browser —
the only interface that shows the card — removing a detached process answered
`process control may only be requested from this machine`, about something that
controls no process. The record could not be removed at all. The same guard on `fresh` and edit-command later
refused the restart button from the LAN browser; both are now gated by `attach` only.

Every removal test passed, because they injected a stub for the gate. A stub
records which routes *consult* a guard; it cannot say what the guard decides
for the caller who actually hits it. The regression uses the real function
against a non-loopback client, which is the only client the bug was ever about.

| DO | DO NOT |
| --- | --- |
| Ask what an endpoint *does* before deciding where it may be called from | Apply a guard to a route because the route is filed near ones that need it |
| Exercise a security gate with the real implementation and the caller it excludes | Prove a gate is wired up with a stub and call that coverage |


## A stored cli_session is not the conversation this resume is writing

Antigravity's resume still passes `--conversation` with the stored id, but
`agy` can create a new conversation anyway. The adapter then tailed
`brain/<old-id>/transcript.jsonl` while the recovery nonce and clearance were
written to a new transcript. The terminal showed the work; structured relay
did not.

The pinned `--log-file` is the only attachment-specific identity. Resume
records size and inode **before** `super().start()` spawns the CLI, then waits
for a `Created conversation` line after that mark. A mark taken in `_run()`
is too late: a fast CLI can write the new id before `_run` starts, and
discovery skips it forever. A truncated or replaced log (shorter, a new inode, or the same inode
rewritten past the old size so the remembered tail no longer matches)
resets the offset to zero so the old byte position cannot hide the new
activation. Discovery never falls back to `cli_session`. `_fresh` still
drops pre-spawn records on the discovered transcript.

| DO | DO NOT |
| --- | --- |
| Discover the conversation from this activation's own log suffix | Tail `cli_session` because `--conversation` was passed |
| Keep replay protection on the discovered transcript | Scan the brain directory for a newer mtime |

## A pinned transcript is worth waiting for

Grok's transcript path is pinned to the attachment id, so the adapter waited
45 s for it and then posted "transcript tailing stopped" and returned. On
2026-09-13 a freshly updated Grok sat on a folder-trust prompt for eight
minutes; the person answered it, the session opened, Grok researched and
answered its assignment, and nothing reached the line — the tail had quit
long before. The notice had been read as noise, not as a fault to act on.

Giving up buys nothing when the path cannot be wrong: the process is alive,
so either the session will open or the process will exit, and both end the
wait on their own. The adapter now warns once — naming the likely cause and
the recovery, "peek at its terminal and answer the prompt" — and keeps
polling until the transcript appears or the process dies.

| DO | DO NOT |
| --- | --- |
| Keep waiting for a transcript whose location is pinned while the process lives | Stop tailing on a timer and leave a live process mute |
| Say in the warning what is probably wrong and what to do | Post a status that names no cause and no recovery |

## A guardrail the captain cannot see is not a guardrail

A root captain created a child line, tried to staff it with the `grok`
preset, and got `HTTP 409` — nothing else, because the agent helper dropped
the server's reason ("'grok' is already attached on 'partyline updates'").
It then assigned the implementation to the grok it already had, on the root
line, in the checkout where the child line's worker had forty uncommitted
files. Meanwhile the child captain, holding the same pack as the root, had
spun up a grandchild with a captain of its own.

Every link in that chain was prose the model could drop: "you do not
implement", "spin up a sub-line", "plus a cwd". The fixes are structural and
each names its reason in the refusal: children stop at a depth cap and the
leaf pack says to staff the line itself; a child line is born in its own git
worktree and a machine cannot attach a process anywhere else; a line with a
child refuses machine attachments ("work goes down, not sideways"); handles
are suffixed instead of refused; the helper prints the detail.

| DO | DO NOT |
| --- | --- |
| Put the reason in the 4xx and print it in the helper | Return a bare status a captain must guess at |
| Vary the pack by depth and enforce the cap server-side | Hand every captain the same "spawn a sub-captain" text |
| Give each child line its own worktree at birth | Let a machine pick the cwd it edits in |

## A resume must stage its backlog, never paste it blind

The explicit resume route spawned the process with no backlog; the first
mention routed to it pasted at t=0. Codex's resumed TUI shows an "interrupted"
banner that eats the first Enter, so the wake sat in the composer unsent —
twice in one morning, each time until a person pressed Enter. Recovery after
a restart never had this problem because it hands codex its unread messages
as the positional prompt of `codex resume`. The route now reads the backlog
first (including the "continue where you left off" notice, filed unrouted so
it rides along) and lets the adapter stage it; an adapter that cannot stage
is given the backlog only after it reports ready.

| DO | DO NOT |
| --- | --- |
| Read the backlog before spawning and let the adapter stage it | Post a notice to a process that has not opened its TUI yet |
| File a resume-time notice unrouted so it joins the backlog | Route it and paste into a composer that drops the Enter |

## A coordination surface nobody uses is prose weight on everyone

The task board and path claims were built when assignment lived only in
chat and two agents could edit one checkout. After the goal field, the
child-line brief, the return path, the staffing board and per-line
worktrees, a full day of captains and workers made eleven task calls — all
reads, because the briefing told every process to look — and zero writes;
claims had never been written at all. Each process still paid for a briefing
section, a rider slot on every wake, and a read call per session. Removed
outright: tables dropped, routes, dialogs, contracts and prose gone.

| DO | DO NOT |
| --- | --- |
| Measure a coordination feature by writes from processes, not by reads the briefing mandates | Keep a surface because it is "harmless" — every process reads its prose |

## A paste into a busy Cursor is a queued steer, not a delivery

Cursor's `agent` accepts a paste while a tool runs and parks it in a steer
queue. The adapter credited the paste and fired a "turn began" receipt, so a
captain's halt order plus two follow-ups read as delivered while the worker
ran an eighteen-minute GPU sweep to completion and relaunched it after every
kill; its transcript never contained any of them. Two probes fixed the facts:
one Enter queues a steer for as long as the tool runs; a second bare Enter
submits it immediately as a new user record with the tool backgrounded; one
Ctrl+C ends the turn (`turn_ended` record) and leaves the CLI alive, a second
exits it; Escape cancels the queued steer, not the turn.

| DO | DO NOT |
| --- | --- |
| Credit a wake only when the transcript's user record contains it | Advance the cursor because bytes reached the pty |
| Send the second Enter for a mid-turn paste; one Ctrl+C for `@!`, confirmed by `turn_ended` | Fire a "turn began" receipt for a paste into a busy CLI |
| Guard the Ctrl+C exit window | Send two Ctrl+C within five seconds |

## A stopped wrapper does not prove its process group stopped

On 2026-09-25, deleting a completed Claude attachment removed it from the
runtime map before `stop()` finished. The record stayed `running`, so resume
refused it, while a later DELETE timed out. The wrapper's `poll()` was not a
reliable signal: bwrap can exit on TERM while its CLI child remains in the
same process group. Escalate against the group after a bounded TERM grace even
when the direct child has exited, verify group disappearance, and bound the
HTTP, DB lock, and websocket broadcast waits. If a local stop cannot be
confirmed, keep the adapter tracked with its live row and post an explicit
failure notice. If a running row has no local adapter, expire its owner and
report the unconfirmed stop; never leave it as an untracked running row or
report success. If the process has stopped and a later DB step times out, do
not restore its adapter after the status callback removed it. Control:
`tests.test_server` covers hanging stops, stale rows, stalled websocket
broadcasts, and timeout after a confirmed stop, while `tests.test_adapter_base`
proves KILL escalation after wrapper exit. A missing process handle after a
timed-out stop is unknown, not proof that there was nothing to stop.

| DO | DO NOT |
| --- | --- |
| Verify the whole process group after TERM and KILL; keep unconfirmed live processes tracked | Infer child-process death from the wrapper's return code or remove a live attachment from runtime tracking before stop completes |

## Keep the topic edit path in the responsive top bar

The resource-budget layout hid `#convmeta` at every width and hid `#convname`
on phones. The topic button is the only direct way to view and edit a line's
topic, so tightening the toolbar cannot make it optional. Keep the name and
topic as shrinking, truncating flex items; compact the controls or give the
identity row its own line on the narrowest screens. `TopBar.test.ts` guards
against hiding either identity element again.

## A no-session timeout does not identify why a CLI stopped

Two earlier glm-flash attaches reached Partyline's 45-second no-session notice,
but that notice alone cannot distinguish a provider error from a CLI crash before
OpenCode wrote a session row. Fresh glm-flash and kimi attaches both created a
session and a briefing user part within milliseconds in the same worktree, with
neither TUI showing a provider error; that reproduces neither failure nor its
cause. The fenced process cannot read the host kernel log, so its absence from
the investigation is not evidence that no kernel-level crash occurred. A person
with host access must collect the kernel log around the original failure time
before assigning a cause or prescribing a provider change.

| DO | DO NOT |
| --- | --- |
| Have a person check `dmesg` or `journalctl -k` around a pre-session CLI crash | Infer a provider failure from a generic no-session timeout or treat fence-limited kernel logs as clean |

## Review mirrors rewound unaccepted line commits on resume

The false assumption was that each worktree could independently refresh its Git
mirror. Mirrors are keyed by line and repository, so detached reviews share the
working line's mirror. Refreshing a review after the working checkout treated the
line's own branch as a sibling and replaced its tip with the last accepted ref.
The objects and index survived, making committed work look uncommitted without a
Git reset or reflog entry. Review binds now reuse the prepared mirror and only
open the review's metadata. The own reflog also needs its full `refs/heads/...`
path relative to `logs`, unlike the branch path relative to `refs`.

`tests.test_mirror_restart` reproduces both failures against the old code and
checks that repeated launch preparation preserves the private tip and reflog
while leaving the accepted host ref unchanged.

A separate operator error treated a machine-token `/api/running` response as
fleet-wide. It is visibility-filtered. A direct service restart bypassed the
recovery plan and left other lines stopped. The restart instructions now call
out this scope explicitly; use the approved request flow to save every line.

## Database fixtures must close connections before removing files

The first native Windows foundation run passed the lock and memory probes but
failed two database tests during cleanup. The false assumption was that
`tearDown` could delete the temporary directory before connections registered
with `addCleanup` were closed. Unix allowed unlinking the open databases; Windows
refused. Register directory removal first and connection closure afterward so
LIFO cleanup closes every connection before deleting files. Native Windows CI
retains these migration and concurrent-owner tests as the regression guard.

## 2026-09-27 — An unready OpenCode resume blocked every attachment

A v2 worker crashed and retained its in-memory transcript claim. Its resumed CLI
wrote the new claim, but the watcher rejected that session as already owned and
returned after 45 seconds without resolving readiness. A later captain mention
waited for readiness while holding the instance-wide ownership lock. Messages,
new attaches, and detach status updates then queued behind that one worker;
processes killed by detach could remain visibly running.

OpenCode delivery now returns pending immediately until readiness is proven, so
it never waits for startup under the ownership lock. A failed v2 watcher resolves
readiness, posts the failure, and stops its process. Claims are released when the
watcher ends and are keyed by activation, so late cleanup cannot release a newer
claim. Regression tests cover the production delivery lock, unrelated attach and
detach, delayed-claim redelivery, crash/resume claim reuse, and watcher self-stop.
Do not treat a live PTY or a written claim as proof that the transcript watcher
is still running or that a queued message was delivered.

The Grok `[partyline-paste:]` marker has never appeared in a real transcript record; on the first live Grok wake after deploy, run `grep -F '[partyline-paste:' ~/.grok/sessions/<cwd>/<session>/chat_history.jsonl` and check service logs for `wake receipt: … matched=wake#N` rather than `unmatched`.

## 2026-10-21 — Cleaning up a task line deleted two clones and every approved commit

A task line's managed worktree held two separate git clones (`argon-backend`,
`argon-frontend`), ignored by the project repository. The implementer committed in
them. When the line was cleaned up, `git status --porcelain` reported the worktree
clean — it cannot see an ignored nested repository — and `git worktree remove
--force` deleted the folder, clones and unpushed commits included. Their review
checkouts lived inside the clones, so nothing survived. `clean -ffdx`, with its
double `-f`, would have done the same: that flag is what lets git delete nested
repositories.

The rule is now one helper, `nested_repositories`, and every place that removes a
worktree or checkout asks it first: line removal, discard, the orphan sweep, forced
retirement, review, scratch and task-review checkouts, retirement's auxiliary
cleanup and the storage clear. A directory holding a nested repository is kept,
reads as not clean, and is named in the result ("kept <path>: contains
repositories …"); `discard=true` does not waive it, and a person moves or deletes
those clones by hand. Task review checkouts use `clean -fdx`, so git itself leaves
nested repositories alone. Do not decide a directory is disposable from `git status`
alone, and never add a second `-f` to a clean.

## 2026-10-25 — A forced retirement deleted its worktree and then reported 409

A task line whose host branch still sat at the base commit was accepted from its fence
mirror, so `preserve` fast-forwarded the real `line/<slug>` ref to that accepted tip while
the removal still held the inspected tip. `_remove` deleted the worktree first and then ran
`update-ref -d <branch> <inspected-tip>`; git refused the stale compare-and-delete, and the
generic "cannot inspect retirement Git state" 409 arrived after the worktree was gone and
both processes were detached. A follow-up preview then read `git: null` (there was nothing
left to inspect) and succeeded without `force_discard`.

Ownership of a host ref is decided before the worktree goes: delete it only while it still
holds the inspected tip, keep it once preservation has advanced it, and never fail after a
destructive step. Git inspection and every missing flag are checked before any process is
stopped, and one refusal names all missing flags at once — `retirement_preview` publishes
`required_flags` so the caller reads them before calling. `tests/test_retirement_safety.py`
holds the exact mirror-tip case, a refusal with a live process and an uncleared goal, and a
Git inspection that fails on the recheck: each asserts the worktree, files and processes are
untouched. The same suite keeps a committed symlink (`CLAUDE.md -> AGENTS.md`) retirable —
tracked paths are judged by Git's mode, so a tracked blob is the line's own content, while
untracked directories, embedded repositories and special files stay refused.

## 2026-10-26 — A generic stall reminder told the implementer nothing about its own work

A weaker implementer (a haiku worker, twice in one day) ended its turn with edits uncommitted
and neither `request_review` nor `blocked(reason)` called. The recovery was already in place —
one reminder per stage, then a `stalled` report — but its body was the fixed line "This task has
no hand-off. Call request_review or blocked(reason)." That sentence is true of every stalled
task and useful to none of them: it never says that the work is sitting there uncommitted, so a
captain ended up relaying the next steps by hand anyway.

The reminder is now built from the line's own workspace state, still exactly one message per
stage with the waiting and open-turn exemptions untouched: a commit past the base means
`request_review` with that full SHA (plus any further edits to commit first), uncommitted
changes mean run the gates and commit, then `request_review`, and nothing changed means
`blocked(reason)`, or `waiting(reason, seconds)` for a long command. The commit check runs
first and reads the line's fence mirror, because a worker's commits live in that private
mirror until accept: the first cut read `git status` first and would have told a worker that
had already committed to go and commit again — the exact loop it exists to break. The dirty
read is read-only (`git --no-optional-locks status --porcelain`), bounded (a capped prefix of
the output plus a timeout) and off the event loop, and any workspace that cannot be read —
missing, unfenced, not a repository — falls back to the old generic line rather than guessing
at work it never saw. `tests/test_orchestrator_stall.py` holds all three texts under 600
characters, a commit that exists only in the mirror while the worktree reads dirty from
outside, the declared-wait and open-turn exemptions, one reminder per stage, and both
fallbacks. Do not assume a recovery message is followed because it is correct: it has to name
the work the process can see, from a vantage point that can actually see it.

## Scarce resources need an explicit slot before work starts

Two tasks started jobs on the same 24 GB device and one exhausted its memory. The
false assumption was that separate task lines and per-process memory budgets also
serialized use of a shared external resource. They do not. Captains can now declare
an exclusive named resource; tasks acquire before starting and release when done.
FIFO queues, identity-bound ownership, lifecycle cleanup and periodic stale-holder
repair replace scheduling slots by hand. `tests/test_line_resources.py` covers grants,
queue order, duplicate calls, bounded input, authorization and lifecycle cleanup on a
scratch database. The mechanism stays client-agnostic and advisory; a name may identify
a device, a port or any other shared capability.

## 2026-10-27 — A pruned worktree can leave an uninspectable directory

Retirement assumed a failed removal would leave Git's registration intact. A nested
worktree guard could instead follow a prune, leaving a directory with no usable HEAD or
index. A merged branch and a clean-looking directory cannot recover staged-only changes
or prove the missing HEAD, so retirement must not guess that this orphan is disposable.
Preflight the nested guards before teardown, keep the Git link and registration while
removing files, and prune only after the directory is gone. Refuse a legacy orphan with
manual recovery steps. `tests/test_retirement_nested.py` covers the refusal and retry,
an interrupted removal, and the orphan diagnostic.

## 2026-11-04 — A visibility rule keyed on mentions hid prose written for people

The root captain's side of a task exchange was hidden whenever every `@mention` in it named a
task process. Captains are told to `@name` only who acts next, so a status update to the person
("Greg, the reader passed review. @impl-5dfad8") named only a handle and vanished from the main
chat; most root-captain messages to the person were stored `task_private=1`. A rule keyed on
who is mentioned cannot tell a message addressed to a process from prose that merely names one.
The rule now hides only a message that opens with task-process mentions, and a data fix
restores the root lead's rows that do not open with an `@mention`. `tests/test_task_privacy.py`
covers opening, trailing and mixed mentions and the migration.

## Git status does not inventory every filesystem object

The worktree cleanup regression tests exposed another false assumption in the old
clean-worktree rule: `git status --porcelain` ignores untracked FIFOs. An empty
status therefore did not prove that deleting the directory would lose no data.
Cleanup now checks the filesystem before removal, refuses unsupported special
files, and scans ignored dependencies for repositories without the usual discovery
depth/skip shortcuts. `tests/test_worktree_cleanup.py` covers a FIFO omitted by Git,
a clone inside ignored dependencies, snapshot restoration, and a clean orphan
whose detached or branch commits must survive. Use Git to classify tracked and
ignored files, and a filesystem guard to prove the directory is disposable.

Ignored-file reclamation must also prove that Git's top-level directory is the
checkout being cleaned and that its own Git link is present. Without that link,
Git walks up to the parent repository, which may ignore the whole worktree folder;
using that classification would delete the orphan's real changes. The missing-Git-link
regression asserts both tracked content and untracked work survive.

### Provider refusals can bypass the transcript

A claimed session and delivered wake do not prove a model call can succeed.
OpenCode v2 can record provider refusals only in its structured application log,
so silence must not become evidence that the implementer ignored the hand-off.
Snapshot the log before spawn, bind its run to the activation claim marker, and
read incrementally off the event loop. Provider-log regression tests cover
interleaved runs, redaction, deduplication, rotation and false-stall suppression.

Keep source and the release version fixed while a gate is running. A suite can
retain the imported version while its helper subprocesses load a later version
from disk; `test_generated_helper_loads_service_package_from_any_cwd` detects
that inconsistent snapshot. Finish edits before starting the full gate.

The TUI run is not necessarily the model caller. OpenCode's standalone TUI
launches a `serve --stdio` child with its own log run id; provider errors belong
to that server. Confirm the child using the parent's serve spawn and the child's
first spawning-process cwd, rather than assigning the next run globally.
The interleaved TUI/server fixture guards this observed process boundary.

Preserve nested encoding in log fixtures. OpenCode writes `args` as a quoted
logfmt string containing a JSON array; decoding the outer string does not yield
a list. The literal quoted-args regression fails if the inner JSON decode is
removed. Reformatting that field into a bare array concealed the binding bug.
## An approved memory raise must reach the running process

Approving a memory request used to detach the worker and resume it with the new cap.
Heavy jobs (Blender, numpy) climb from 80% to 150% of budget in seconds, so the process
hit the old backstop before the restart finished, and even a timely approval killed the
running job. A budget change is a cgroup property, not a launch property: approval now
runs `systemctl --user set-property --runtime` on the live scope and verifies
`memory.max`, restarting only when that is unavailable. `create_task` also accepts
`memory_limit` so a heavy line starts with the right budget instead of needing a raise.
Tests: `tests/test_memory_live_raise.py`.

## A process that never reads stdin turns every wake into a replay

Raw processes running scripts that never read stdin were typed the whole unread backlog.
The tty echoed it until its 4095-byte input buffer filled, the write stalled, delivery
failed before the cursor was credited, and every later wake replayed the same stale
messages. The echo filter only dropped whole lines, so the truncated first line of the
echo was posted under the process's own handle. Bound what you type into a pty to far
less than its buffer, treat a prefix of recent input as echo, and credit a process with no
transcript on the completed bounded write rather than on output it may never produce.
Tests: `tests/test_raw_bounded_delivery.py`, `tests/test_delivery_gate.py`.

## A claim token is written at the end of a resumed transcript, not the start

The false assumption was that a session's claim token lands near the top of its file, so
scanning the first 512 KB proves ownership. A resumed Claude session appends its new
activation's token to a transcript already dominated by request blobs; on 2026-11-07 yue2's
landed at byte 723K of 940K, was never found, and no tail attached — every wake stayed
uncredited and the agent's replies never posted. The exited first activation's `_CLAIMED`
entry (it never reached `stop()`) also blocked the pinned-file fallback. Scan the head and
the tail window, apply the cwd check to the token's own record, and hold claimants weakly and
only while alive. Tests: `tests/test_transcript_scan.py`, `tests/test_claude_adapter.py`.

## 2026-11-07 — On Windows a detached process's stdin is a "terminal", and a dialog click moves the mouse

Two bugs found by Greg on the first real Windows installer. (1) A background helper is started with stdin on
the NUL device, a character device, so `isatty()` is True: the helper kept the `[y/N]` prompt and asked
"Share this region?" in `helper.log`, where nobody could answer. Never trust `isatty()` alone on Windows; a real
console is one where `GetConsoleMode` succeeds, and a background run (`run --log`, autostart, the frozen exe)
must use the native dialogs regardless. (2) Control was revoked the moment it was granted: the kill switch
compared the pointer with where it was at the grant, which is where the dialog's Yes button was, and a person
always moves the mouse after clicking. Takeback now arms on the agent's first injected move and baselines from
the agent's own point; Ctrl+Alt+Esc works at any time. Tests: `tests/test_helper_dialog.py`,
`tests/test_helper_windows.py`, `tests/test_screen_control_helper.py`.

## 2026-11-07 — Claim markers in tool output

The false assumption was that a claim marker in a transcript can only have been written by an attachment's own harness.
After the 2.92.0 restart opus2's speech stopped reaching the chat: it had run `systemctl --user list-units`, whose
output printed other processes' command lines — briefings and their `[partyline-claim: <other id>/<nonce>]` markers —
into a tool result. `foreign_claim` saw a stranger's marker and, because a resumed session has no new nonce yet when the
tail opens, found none of "ours", refused the file, and the tail returned for good. A process can print anything, so
a stranger's marker proves nothing when the file also carries markers naming this attachment (any prior nonce): such a
file is a resume, and only this activation's own nonce opens the speech gate. A refusal now keeps watching and recovers
if this activation's nonce appears. Follow-up: count markers only in the user/prompt records the harness wrote, per
adapter record vocabulary (claude, codex, opencode and the rest differ); until then, never print other processes'
command lines into a transcript. Tests: `tests/test_claim_marker_adoption.py`.

## 2026-11-11 — A probe that wakes an idle server to ask how it is doing is a poll

The false assumption was that loop responsiveness needs a heartbeat. `event_loop_lag.py` slept 100 ms in a loop to
see whether the sleep came back late, and `loop_watchdog.py` ran a thread that woke every 100 ms to read a beat the
loop had to write: an idle server did ten wake-ups a second, twice, to learn nothing. Its warnings could not say
what was slow either; they guessed from an overlapping tick. Delay is a property of an operation, so measure the
operation: each HTTP request, websocket send (enqueue to send) and every adapter callback into the runtime reads a monotonic clock at both
ends and warns past the same 250 ms, at most once per name per 10 s, compared on the next event rather than by a
timer. An idle server now does nothing. The watchdog's one extra, a stack from a loop that never returns, cannot be
had from a finished operation, so `SIGUSR1` prints every thread's stack on demand (`faulthandler`, code locations
only). Time at the choke point (the base adapter's callbacks, the websocket sends), not per tail: round after round
found another adapter path that called the runtime directly. Keep log names to route templates and fixed words; a hook URL carries a capability token. Tests:
`tests/test_op_timing.py` (fake clock, no waits, and a check that the idle path creates no timer).

## 2026-11-11 — A "nothing was delivered" notice posted to the line wakes nobody

The false assumption was that telling the line is telling the speaker. A captain @mentioned a task worker that had
already detached; the router noticed and posted `⚠ @name was mentioned but is not attached — nothing was delivered`
as an ordinary line message. That wakes no process, so the captain ended its turn believing the work was handed off,
and the line sat idle until a person read it. The captain saw the notice only on the next human message and then
guessed a cause (that the server holds mentions back) that had nothing to do with it. Every "reached nobody" outcome
(not attached, held back on another line, a former captain, an unknown handle) was a line message or a non-waking
private one. For an agent speaker they are now collected per spoken message and sent once as a private system
notice that rings the speaker — the same path the held-back notice for another task's worker already used — naming
each handle, why, and the concrete remedy (`restart_implementer` / `restart_reviewer` / `message_task` with the
task's `conv_id`, or the reachable captain). People keep the line notice. The notice is a system message, so it
cannot start a loop or count as a request on the return path. A notice meant to change what its reader does next
must reach the reader as a wake, not as text on a page it may not read. Tests: `tests/test_unreached_notice.py`.

### A promise is not a wake

A captain promised to integrate work after checks completed, but every worker was
detached and no wake was registered. The false assumption was that a future action
in a status message would arrange its own continuation. Check structured open work
at turn end and surface a stranded tree immediately; register an actual wake for
future work rather than relying on prose.

## 2026-11-12 — A captain that detaches itself on a timer cannot see new work arrive

The false assumption was that "detach everything, yourself last" was safe to leave to the captain. A self-detach
stops the CLI before its last message is relayed, so the captain worked around it: a background `sleep 90` followed
by its own `DELETE /api/attachments/<id>`, started just before its closing message. The timer is blind. The new
idle alert woke the captain with real work seconds after one such message; the timer fired 87 seconds later and
stopped it in the middle of that work, during a compaction, with no report. The same rule read "completely blocked
waiting on a person" as "asked a person a question", so the captain left after every question and had to be resumed
for every answer; the CLI greeted each such resume with a synthetic `No response requested.` that was relayed as
speech. The rule is now the one a person stated: a worker detaches nothing, a captain detaches other processes, and
a captain detaches itself only when a person explicitly tells it to or through a handover. The server enforces it:
a captain's own detach is refused unless it names the person who asked (`?told_by=<handle>`), and a captain-called
`attachments/close` leaves the caller attached. The Claude adapter no longer relays the CLI's synthetic filler. A
rule a process can satisfy with a timer will be satisfied with a timer; put the gate in the server. Finding out who
had detached it took a transcript read: the detach audit lines added after an earlier incident were logged at INFO
under loggers the service leaves at WARNING, so the journal held none of them. Those loggers are now configured, and
a test reads the configured output rather than `assertLogs`, which sees a record whether or not it would be written.
Tests: `tests/test_self_detach.py`, `tests/test_server.py`, `tests/test_line_process_routes.py`,
`tests/test_claude_adapter.py`, `tests/test_access_logging.py`.

## 2026-11-12 — A new alert must be run against an old database before it ships

The false assumption was that every unacknowledged report is open work. Retiring a line never acknowledged its
reports, so a long-lived root held 62 of them from lines closed weeks earlier. The idle alert shipped with tests
that only ever built a fresh tree, and its first act on the real one was to recite all 62, one by one, to the room
and to the captain. The alert now walks only live lines, ignores a retired line's reports, and names five items
before counting the rest. Its sibling shipped the same day with the mirror-image flaw: "an unknown handle wakes
the speaker" was tested with a made-up name and met real prose, where `@mention` and `@names` are words. It woke
the captain three times in a row over its own apologies. Unknown names in code, or in a message that reached
someone, are no longer reported unless they resemble a real handle. A check that reads accumulated state or free
text needs a regression built from that state and that text, not from a clean fixture. Tests:
`tests/test_captain_idle.py`, `tests/test_unreached_notice.py`.

## 2026-11-12 — "Small, synchronous" database writes were the event loop's longest stalls

The false assumption was that a one-row write is fast because the statement is. In SQLite's default
rollback-journal mode every commit syncs the journal, the database and their directory, and every commit here ran
on the event loop. On an idle disk that is under a millisecond; beside a test run or a build it reached 3.6 and
7.4 seconds in the journal, with the stack in `commit` each time. A harness receipt gives up after five seconds,
so those stalls surfaced as "turn receipt never arrived" and a turn that never closed. The database is now
write-ahead with `synchronous=NORMAL`, and its checkpoints run on a worker thread woken by write volume
(`partyline/db_wal.py`). One sync remains on the loop, measured with `strace`: SQLite syncs the log's header when
the log restarts after a completed checkpoint, about once per 500 writes rather than on every commit. The second-largest source was Claude transcript discovery: while
one attachment waited for its session, every write to any Claude session on the machine re-read up to a megabyte
of each of 472 transcripts, on the loop. It now reads only sessions written since the process started and changed
since they were last read. Measure a blocking call where it runs, under the load it will meet, not on a quiet
machine. Tests: `tests/test_db_wal.py`, `tests/test_claude_adapter.py`.

## 2026-11-12 — A request that waits holds the restart that is waiting for it

The false assumption was that a long poll is free while idle. Each MCP bridge kept one 55-second request open;
uvicorn stops listening first and then waits for every open request, so each restart with live processes sat
13 to 45 seconds refusing connections before shutdown began, and the request timer logged a "slow operation"
line a minute. The tool-list watcher is now one pushed stream per bridge, and the server ends its open streams
before uvicorn waits on connections (`StreamClosingServer`). Any response the server holds open needs an owner
that closes it at shutdown. Tests: `tests/test_capability_stream.py`.

## 2026-11-12 — A listing that grows with history stops showing the present

The false assumption was that a root's task list is its board. `GET /api/conversations/<root>/tasks` returned every
task the root ever had, oldest first; retirement archives the line and leaves the task row. On the root this was
found on, that was 193 tasks and 636 KB, none of them live, and the MCP reply is cut at 20,000 characters: the
captain's `tasks` tool showed only weeks-old retired tasks and would never have reached a live one. The route now
lists tasks on live lines unless `include_retired=true`, the MCP tool drops unset fields and cuts long prose so a
board fits the reply, and a task name reused after a retirement resolves to the live task. The same growth filled
the database: each forced retirement stored a 5 to 10 MB inventory of every ignored file and rewrote it at five
stages, on the event loop, until one audit table was 428 MB of a 509 MB file. The inventory is now stored
compressed and packed in a thread, and old rows are packed once at startup. Anything a bounded reader consumes
must be bounded where it is produced, and tested with a history as long as a real one. Tests:
`tests/test_task_refs.py`, `tests/test_orchestrator_mcp.py`, `tests/test_retirement_force.py`.

## 2026-11-12 — A waking notice must not be re-earned by the reply to it

The false assumption, a second time in two days, was that a notice which is not itself routed cannot loop. The
unreached-handle notice wakes the speaker; woken by nothing else, the speaker answers it, and the natural answer
names the same handle ("@worker is detached, restarting it"), which earned the same notice and another wake. The
notice now remembers what it last told each speaker and stays quiet while the speaker's only wake since has been
that notice. Another delivery to the speaker, or a later message of its own that reaches the handle, makes the
same slip news again; a message that merely does not repeat it does not (review broke that shortcut with a
two-message turn). For every notice that wakes a process, ask what
the process will say next and whether those words re-trigger it. Tests: `tests/test_unreached_notice.py`.

## 2026-11-12 — A watcher that reads the file it watches can wake itself

The false assumption was that reading is silent. The OpenCode v2 watcher opened a read-only SQLite connection for
every read of OpenCode's store and closed it afterwards. Closing a write-ahead database closes its `-wal` and
`-shm` files even for a reader, and that close is a file notification on the very names being watched, so every
read caused the next one. The watcher never waited: 237 reads a second measured in review, each on the event
loop, a full core whether the process was working or idle, with the store's size and mtime unchanged throughout. The
service sat near 6% CPU before an OpenCode process attached and at about 100% afterwards, and ordinary requests
showed up as 500 ms "slow operation" lines. A first fix blamed terminal redraws, made each read cheaper and left
the loop spinning faster (2,885 reads a second); the review found the real cause by counting notifications with
nothing writing. A second fix shared the one connection with a worker thread and closed it on the loop thread
when the watcher was cancelled, which crashed the interpreter; the connection is now used and closed under a lock. The
watcher now keeps one connection for its life, asks `PRAGMA data_version` whether another connection committed
before listing anything, lists row ids without bodies and fetches only rows that are not settled, in a thread;
once a session is claimed, terminal output no longer triggers a read. Because a notification can precede the
commit it announces becoming visible, and a read that found one commit can still be short of the next, every
notification earns one later look, which arms nothing further and is dropped if the store fails. Two smaller faults in the
same adapter: a turn started by a background job or subagent finishing (a `synthetic` row, no user row) showed no
working badge and never ended for the return path, and a compaction first seen while it was running was never
counted. When an event wait replaces a poll, prove the watcher is quiet when nothing happens: count its wakes
against a store nobody is writing. The Codex thread-history reader had the same fault (8,661 reads a second in
review) and so did OpenCode v1; both are fixed in the same release ("Read-only SQLite connections can wake their
own watchers"). Hermes already kept one connection. Tests: `tests/test_opencode_v2_adapter.py`.

## 2026-11-12 — A form that does not know a field must not reset it

The false assumption was that a preset save carries the whole preset. The Settings preset form sends only the
fields it knows, and `PUT /api/presets/<id>` wrote the defaults for the rest, so editing a title silently reset
`max_instances` and `auto_compact_tokens` to 0. Adding the compaction override made it visible. A save now keeps
the stored value of any knob the client did not send (`model_fields_set`), while an explicit value, including an
explicit `null` or `0`, still wins. Tests: `tests/test_compaction_limit.py`.

## 2026-11-12 — A fresh session on an old attachment must not reuse the attachment's session id

The false assumption was that a new CLI session for an attachment can always take the attachment id as its
session id. Claude, pi and grok pin their session to that id, so starting a second session on the same
attachment either collides with the old transcript or reopens it, which defeats a fresh start. A rotation now
stores a new `session_pin` on the attachment and every launch, resume and transcript lookup uses
`pinned_session(att)`, which falls back to the attachment id for attachments never rotated. Tests:
`tests/test_compaction_rotation.py`.

## 2026-11-12 — "Resumable" is the adapter's answer, not one column's

The false assumption was that a session home with no recorded session id holds nothing a resume needs. pi pins
its session to the attachment and keeps the transcript in the home, recording no id, and its resume route
accepts that. Behind a manual, confirmed Clear the rule cost a session only to a person who confirmed it; made
automatic at every process stop, it deleted the only copy of a session that could still be resumed. Found by the integration review
of the batch, not by the task's own three rounds: nothing on the machine that built it has a pi home. A rule that
was safe behind a confirmation needs re-reading when it becomes automatic. Tests: `tests/test_storage_cleanup.py`.

## 2026-11-12 — One descriptor per watched file needs a limit raised to match

The false assumption was that the default open-file limit is roomy. On macOS it is 256, and the native watcher
there (kqueue vnode events) holds one descriptor for every watched file. A Claude adapter watches every Claude
transcript on the machine for its whole life, so a few attachments used the limit up. The failure then surfaced
somewhere else: the next `open` anywhere fails, and an OpenCode v2 watcher that got "[Errno 24] Too many open
files" stopped its process, so a captain detached and work stopped. Linux never showed it, because inotify
watches directories and the service limit is high. The server now raises its own soft limit at startup as far as
the host allows (`partyline/fd_limit.py`), trying the lower ceiling macOS enforces, and warns with the remedy
when it cannot. A design that spends a per-process resource per watched object must check that resource's
default on every platform it runs on. A Claude adapter on macOS no longer holds a descriptor per existing
transcript (2.114.2; see the lesson on a kqueue watch of every transcript). Tests: `tests/test_fd_limit.py`,
`tests/test_launch.py`.


## 2026-11-12 — A process does not need to be offered every tool it may call

The false assumption was that `tools/list` should carry every tool the attachment's capabilities allow. A root
captain was handed about fifty schemas (Blender, render checks, 3D uploads, handover, eight screen-control tools)
and a client pays for the whole catalog on every turn, whether or not the process ever calls one. Listing and
permission are now separate: `partyline/mcp/catalog.py` lists the everyday tools in one line each and runs the
rest through `captain(op, args)` and `extras(op, args)`; `guide()` lists every callable tool with a line and
`guide(topic=<tool>)` gives its full text and schema. Calling a hidden tool by its own name still works. Clients
that never re-list keep their screen-control tools behind `extras`, because they cannot gain one when a share
starts. A per-role table (`tests/test_mcp_role_matrix.py`) fails if any role loses a tool it could call before.
Tests: `tests/test_mcp.py`.

## 2026-11-12 — A listing that includes history grows without bound

The false assumption was that a line's staffing, overview and task board stay small. Retired task lines were
listed forever, each with its reports and findings, so a busy week made every captain call cost more than the
last. The listings now return live lines first and a page of retired ones, with `lines_total` and a
`next_offset` (or `retired_more`) saying how to read the rest. Tests: `tests/test_listing_bounds.py`.

## 2026-11-12 — A system notice that asks nothing of the reader is not worth pasting

The false assumption was that every system notice should ride the next digest of every process. "Waiting, not
stalled", reaction echoes on old messages, "resumed" and "ready after restart" lines asked nothing of the reader and were most of the system text a process received in an hour. Each notice
is now classified in `partyline/notice_policy.py`: a registry of the informational ones, and anything unknown
is needs-action, so a new notice type fails safe. Only needs-action notices reach a process; every notice is
still stored, broadcast and shown to people. A reaction is a notice only when a person reacts to the process's own
most recent message on the line: that may be the whole answer to "shall I proceed?" and must wake it, any emoji.
A reaction on an older message, or from another process, posts no notice and wakes nobody; the process reads it
with `read_messages`. (A first cut dropped every non-❌ reaction and would have stalled a process waiting on a 👍.) Tests: `tests/test_notice_policy.py`, `tests/test_reactions.py`.

## 2026-11-12 — "Unseen" on resume is not "never pasted"

The false assumption was that the delivery cursor says what a resumed process has already read. The cursor
advances only on proof of a paste, so a paste whose proof was lost (the process died first) left messages
"unseen" that the process's own kept OpenCode v2 session still held, and a restart pasted them again, about
25,000 characters for thirty messages. A resume now reads the kept session's own user records
(`partyline/adapters/bundled/opencode/seen.py`), credits and skips what it holds, and pastes every other message in full, oldest first, with one line naming the
skipped ids and `read_messages(after_id=…)`. Any failure to read the session replays everything, which is the safe direction. A message counts as seen only
when its whole digest line (speaker and full body, JSON-decoded) sits on its own lines in a record pasted after
the last paste the cursor credits; a first cut matched first lines as substrings and hid a new "yes" or "stop"
behind an older, longer line. A fresh instance without the kept session is replayed everything. Tests:
`tests/test_resume_replay.py`.

## 2026-11-12 — A reminder repeated on every delivery is not a reminder

The false assumption was that the `(cwd git: …)`, `(reminder: …)` and `(captain pack: …)` lines should ride every
digest. They are state a process already holds; repeated, they were a few hundred characters per wake for the life
of the process. `partyline/digest_suffix.py` sends a line when it is new, when it changed, when the digest that
last carried it was never proven delivered, and on every eighth delivery. The briefing carries the same text for a
process that has not yet seen one. The count belongs to the attachment's adapter, so a restart or rotation starts
again with the full suffix, and a compaction clears it too: the summary drops the lines. Tests:
`tests/test_digest_suffix.py`.

## 2026-11-12 — `request.base_url` is not an address a reader can open

The false assumption was that the origin a caller dialled is a link everyone can follow. An upload from a process
that dialled `0.0.0.0` stored a digest line with `http://0.0.0.0:…/api/media/…`, and the same text went to people
and to other processes. Digest lines and file listings are now host-relative (`/api/media/<id>/slim`); a process
prefixes its own `PARTYLINE_API`, and `get_media` takes the id. Tests: `tests/test_media.py`.

## 2026-11-12 — A size bound on a resume paste is not safe when the cursor follows the paste

The false assumption was that a resume backlog could be cut to its newest 8,000 characters because "the rest can be
read with `read_messages`". The delivery receipt credits the cursor to the highest id of the paste, so a bound on
messages the process had never seen moved the cursor past them: a stopped worker with fifteen assigned messages was
pasted ten, its assignment was not among them, and nothing stayed pending. Only messages the kept session *provably*
holds may be left out; every other message is pasted in full, oldest first, on every adapter, and the lead line
describes only the skipped ones. The saving is smaller than the first table said (30 unseen messages cost the full
30,698 characters) and honest. `scripts/context_budget` now reports the unseen and the seen case separately.
Tests: `tests/test_resume_unseen.py`.

## 2026-11-12 — A text that names a tool is wrong once the tool is no longer listed

The false assumption was that every tool a pack, notice or error names is in the reader's `tools/list`. After the
catalog diet the captain pack still said `restart_implementer(conv_id)`, handover notices said `accept_handover(id)`
and the reminder said `docs_read(...)`: names a captain cannot see. Each such name now carries its route in the same
sentence (`captain(op="...", args={...})`, `extras(op="...", args={...})`), `guide(topic="captain")` explains the two
doors, an unknown captain op says where the valid ones are listed, and the appointment notice says `captain(op,
args)` is now available to a process appointed lead mid-session. Test: `tests/test_tool_names_in_texts.py` walks the
string constants of the modules that write such text.

## 2026-11-12 — A task notice has no meaning once its task is settled

The false assumption was that a worker is never handed a review request, stall reminder or restart note after the
work it asks for has ended, because the notice was delivered once. The delivery cursor does not always move: an
unproved paste, a held wake flush and a resumed session's backlog all re-read everything past `last_seen`. After
`review_verdict` approved a task, every later wake of the reviewer (the captain's accept, a report wake, an
unreached notice) pasted the same "Review round 1" brief again, three times in one batch on macOS, until the
captain detached the workers. A report whose wake never went out was also retried "including after an
acknowledgement", so `request_review` or `report` on an acknowledged report could ring the captain again.
Delivery now drops, at delivery time, the task server's in-flight-work notices to a worker of an approved or done
task that were sent before it settled (`partyline/settled_mail.py`, used by `deliver_pending`, the held-wake flush
and the resume backlog), and an acknowledged report is never claimed for a wake again. A changes-requested task
still delivers. Tests: `tests/test_settled_task_mail.py`.

## 2026-11-12 — A worker asks for scope as it trips over it

The false assumption was that merging later filings into the pending request (7a0ffbc3) was enough. A worker
that learns it needs a path only when the fence refuses a write still files one path, waits for a person, resumes,
and trips over the next one: a task needing six paths stalled six times even though six paths are one decision.
The worker pack, the task pack, the attach briefing and the 400/403 refusals now tell it to file every path it
will need in one request, and `create_task(write_set=[...])` lets the captain pre-grant them before the implementer
starts, through the same validation (`validate_grantable`) and authority (`machine_grant_error`, shared with
deciding a request) as an approval. Tests: `tests/test_write_set_requests.py`, `tests/test_task_write_set.py`.

## 2026-11-12 — A raw helper in the worker count is still not a staffed role

The false assumption was that a raw process counted in the worker total is a staffed worker, so an agent resuming
it needs a preset trait. `counts_toward_total` only decides memory admission. On a captain handover the new
captain deleted the idle-check helper, edited its command and resumed it, and the resume answered 403 "preset
'raw-idle-check' cannot be staffed as implementer"; a person had to resume it after every rotation, although the
same captain was allowed to delete and re-point it, which is the stronger act. Every raw process that is not a task
worker, captain or successor is now a helper whatever its count (`preset_roles.is_helper`); the deprecated heartbeat
is untouched. Tests: `tests/test_helper_resume_roles.py`.

## 2026-11-12 — A handover reply is not "both sides confirmed" until the server says so

The false assumptions were that the other captain's confirmation always arrives and that `?` is an answer. A
caller that confirmed first read `from_done:false` in its own reply and had no way to tell a pending handover from
a finished one; when the old captain was detached before it confirmed, the flag never flipped and the handover
waited out its 30 minute timeout. Live jobs were listed as `pid 70882 ... ?; cwd=?` because only `/proc` was read,
which macOS lacks. `complete_handover` now reports `completed`, `old_captain`, `awaiting` and a sentence; an old
captain that has left no longer blocks the new captain's confirmation; and `job_details.describe` reads `ps` and
`lsof` on macOS and states why a command or directory is unknown. Tests: `tests/test_handover_complete_state.py`,
`tests/test_handover_job_details.py`.

## 2026-11-12 — Reopening a task must not revive what settling consumed

The false assumption was that clearing `settled_at` on `reopen_task` was harmless. The stale-notice filter keyed on
the settled state, so after a reopen the review requests and stall reminders nobody had read before approval were
back in the worker's backlog and pasted again ahead of the reopen. `reopen_task` now records `consumed_through`, the
highest message id from before the task settled, and `settled_mail.is_stale` drops in-flight-work notices at or
below it whatever the status; the reopen notice and the new cycle's own requests have higher ids and still deliver.
A late `complete_handover` from the old captain after the new captain completed the handover is answered with
`Already completed; this call changed nothing` and changes no row. Tests: `tests/test_settled_task_mail.py`,
`tests/test_handover_complete_state.py`.

## 2026-11-12 — Settling stamps what existed, but a restart writes new notices afterwards

The false assumption was that every notice that could be replayed to a settled task's worker predates the
settling. A restart files its "continue" note when the worker comes back, after `settled_at`, so a timestamp rule let
the reviewer be told to continue an approved review; the first assignment ("Implement this task") was missing from
the notice list; and an acknowledged report wake was only dropped on resume, not on the live and held paths.
`settled_mail` now treats restart and revival notes (`CONTINUATION`) as void for as long as the task is settled,
whenever they were written, adds the assignment to the in-flight notices, and drops wakes for acknowledged reports
at every delivery choke point. `reopen_task` consumes everything up to the reopen (`consumed_through`), so only the
reopen and later mail reach the worker. A test that samples a child's `/proc` must wait for a readiness line from
the child, not for `Popen` to return. Tests: `tests/test_settled_task_mail.py`, `tests/test_handover_job_details.py`.

## 2026-11-12 — The restart debrief is a second route to the same wake

The false assumption was that filtering the notices filed for a worker covers a restart. The reattach coordinator
also posts one public "Continuation debrief: Continue the work that was interrupted" note and forces it into the
backlog of every process it resumes, bypassing the audience rules; an approved reviewer was told to continue by a
real restart. `addressed_backlog` now ignores those forced ids for a worker of an approved or done task. The notice
list also missed the reopen assignment ("New work on this task, reopened") and "Review SHA changed", so a second
approval replayed the first reopen. Every `tell(...)` to a worker in `orchestrator_*` was listed this time. Tests
run the real `ReattachCoordinator`, not just `announce_if_interrupted`, and repeat the reopen cycle:
`tests/test_settled_task_mail.py`.

## 2026-11-12 — Listing the notices that go stale is whack-a-mole; classify by who they are for

The false assumption was that a list of task-server phrases covers the mail a settled task's worker should no longer
read. Each review round found one more phrase (restart note, assignment, reopen note, admission refusal), and the
public reattach banner reached the next live wake because the startup filter only guarded the startup paste.
`settled_mail.is_stale` now voids every private system notice addressed to a worker of an approved or done task
that was filed before the settling (and, after a reopen, at or below `consumed_through`), whatever its words; only
mail filed after the settling and a short list of restart notes (`CONTINUATION`, including the public reattach
banner) are treated by time or kind. A write-set or memory notice that arrived between settling and a reopen is
consumed with the rest; the reopened worker files again. Tests: `tests/test_settled_task_mail.py` (real
`ReattachCoordinator` followed by a live wake; failed admission, recovery, approval).


### A debounced invalidation push is not a snapshot freshness barrier

False assumption: waiting half a second after an action and expiring a UIA tree after three seconds
would keep the agent's state aligned with a visible browser change. UIA may deliver a later event,
and a helper push can still be coalescing when a server read reuses the tree. Dropping the tree also
lost the baseline needed to show a state change on an otherwise stable element id.

Increment the helper's per-grant counter in the native callback, authorize cached reads only with a
live subscription and matching counter, and label capture races. Retain the previous tree for state
deltas; compare enabled/value/selection as well as identities. `tests/test_screen_state_truth.py`
covers in-flight pushes, changes during/after capture, continuation epochs, dead subscriptions and
legacy fallback without real elapsed-time waits. `inspect` reads current UIA independently from the
retained snapshot; use the manual retest in `docs/screen-helper.md` to distinguish Chrome accessibility
state from Partyline staleness.

A state delta must compare semantic fields, not layout, focus or pattern-list noise. Counting a
scroll's rectangle shifts as updates can mark a Document changed and fold away the link whose
enabled state actually changed. The layout-shift regression in `tests/test_screen_state_truth.py`
requires that link to remain visible. A live/snapshot mismatch also takes precedence over ancestor
evidence in either direction; a disabled ancestor must never conceal stale state on the target.

### Chrome renderer failure does not remove the browser UI

A page session can stay attached after its renderer crashes. Assuming every mapped
CDP target remains readable stranded the agent on “Aw, Snap!” and hid Chrome's own
Reload button. Keep renderer health separate from consent, observe crash/detach events,
and allow reads to use UIA. The no-fallback rule protects actions from double dispatch;
it does not forbid read fallback. `tests/test_cdp_recovery.py` covers the dead renderer,
UIA controls, reload, automatic read recovery and revoke races.

A renderer command on a crashed Chrome session can remain unanswered rather than
returning a crash error. Probe only after `Inspector.targetReloadedAfterCrash`;
known-crashed reads must reach UIA without a renderer round trip. The recovery fake
leaves evaluate/AX/frame-tree commands pending and drives their deadlines with a
fake clock, so an immediate synthetic error cannot hide a ten-second stall.

An approved browser socket dropping is distinct from approval refusal. Treating both
as a permanent refusal stranded standing window grants because only the local picker
reset the state. Dropped sockets may reconnect on demand; new grants and explicit
reloads can retry refusals, all under one helper-wide 60-second prompt budget.
`tests/test_cdp_reconnect.py` uses a fake clock for disconnect, standing/local regrant,
reload, cooldown reporting and concurrent request storms.

Starting Chrome approval outside the operation queue is insufficient if a page action
then awaits that approval task. The Allow prompt has no deadline, so such a reload
held the entire window queue and survived revocation. Reload now starts approval and
returns a failed, explicit retry instruction immediately. The blocking-connector test
in `tests/test_cdp_reconnect.py` proves reads and UIA actions continue while the prompt
is unanswered, approval cannot silently reload, and revocation cancels the pending attempt.

### Pixel budgets must survive integer sizing

A proportional resize rounded to nearest whole pixels can exceed its total pixel budget:
4000×3000 fitted to 700,000 pixels became 966×725 (700,350). Assuming the floating-point
scale alone enforced the cap was false. Floor each positive output dimension before resizing;
`tests/test_helper_window_look.py` checks both the longest edge and total pixels after capture.

### Surface protocol handler failures to their test waiter

An integration test waited forever after a WebSocket handler's helper-version assertion failed:
assuming a handler exception would fail its parent test was false. The server logged the exception,
but the completion event remained unset. The fake protocol handler now sets completion in `finally`
and propagates its saved exception in the test, so capability-version failures report an assertion.

### A look generation is independent of the window event clock

Assuming every window event invalidated a look made a clock or spinner starve captures and marks.
Look generations now change only with a new look. Capture-time events produce a `changing` note,
while named actions retain source-scoped target checks and point actions retain their geometry and
input guards. Tests cover unrelated changes, repeated mark actions and a busy continuation.

### A JavaScript modal is page state, not a broken CDP connection

A live renderer can withhold CDP replies while a JavaScript dialog is open. Assuming
that every missing reply meant transport interruption left reads and input waiting
for their deadlines and gave no way to dismiss the modal. Track Page dialog events,
wake pending commands on opening, refuse renderer work while open, and expose an
explicit consent-guarded dialog response. Keep extension attachments alive until the
close event. Preserve whether a command was sent, including through cleanup: a dialog
that interrupts an evaluation is unconfirmed even when no Input command was sent.
Fake modal tests with withheld replies guard this behavior without real waits.
