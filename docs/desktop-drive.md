# Desktop drive server contract

A paired helper opts in with `capabilities: ["drive", "drive_needs_input"]` in its protocol 1 hello.
The server grants one session at a time across all computers. Only the paired
account can connect directly, approve a request or choose where its screen and
speech go. A process grant belongs to one attachment activation on its home line.
Disconnect, revocation, replacement of the helper connection or the end of that
activation ends the grant. Pending requests and frames live in memory.

## Control and consent

* The person reads `GET /api/desktop/status` and posts to `/api/desktop/connect`
  with optional `device_id` and `conv_id`. Specify the computer when several are
  online. The account's chat sockets receive `desktop_status` snapshots containing
  `devices`, `active` (including `status`, `text`, and recent `messages`) and
  `pending`. Changes to requests also send `desktop_approval`.
* A process calls `desktop_request(reason, device_id?)`. The person decides with
  `POST /api/desktop/requests/{req_id}/approve` or `DELETE /api/desktop/requests/{req_id}`.
  After private approval, prefer `desktop_look(include_image=false)` + `desktop_act` batches for
  standard UIA-backed work (see [Direct eyes and hands](#direct-eyes-and-hands-desktop_look-desktop_act-desktop_find)),
  or call `desktop_drive(instruction, timeout_s?, max_turns?, read_only?,
  include_final_elements?)` for non-UIA/canvas visual tasks (see [Delegated sub-goals](#delegated-sub-goals-desktop_drive)).
  Call `desktop_release()` when finished. These specialist MCP operations are also
  available through `extras`. Their HTTP equivalents are POSTs to
  `/api/conversations/{conv_id}/desktop/{request|drive|look|act|find|release}`.
* The person can POST a JSON object containing `text` or a raw audio body with
  its `audio/*` content type to `/api/desktop/utterance`. The browser supplies
  `?session_id=<grant>` for both forms. A stale grant returns HTTP 409.
  Disconnecting the request cancels the running directive. A click or key interrupts
  the agent's active work (a directive, a `look` or `act` call, or held keys) and transfers control to
  the person, who can continue with the same frame and pointer history. While the agent is idle between
  calls, for example waiting for an answer in chat, a click or key does **not** revoke its grant; it only
  appears in the next `user_clicks`. Double Escape or `POST /api/desktop/disconnect` always ends the
  session, and the process must then request fresh approval.
* After a takeover the status carries `paused_owner_label` (the agent that held the grant, while it is
  still attached). `POST /api/desktop/resume` (people only) hands the desktop back to that agent without
  a new approval and tells it privately. It is HTTP 409 when no agent is paused, the agent detached, or
  the desktop is busy. Meanwhile the agent's own calls get a 409 saying to ask for a hand back.

The live bar’s **Hands-free** switch turns off chat Hands-Free in this tab.
Speech sends automatically after the configured pause. Hiding the bar or tab
stops the microphone and discards queued takes.

## Delegated sub-goals (`desktop_drive`)

For coding and orchestrator agents, `desktop_look(include_image=false)` + `desktop_act` batches are
the **primary fast path** for standard UIA-backed workflows (up to 12 deterministic steps per call,
guarded by `guard_divergence`). Use `desktop_drive` as the **secondary visual/delegated path** for
voice mode (`/utterance`), non-UIA/canvas screens, or messy visual steps where UIA controls alone
are not enough—as well as bounded planner sub-goals when visual reasoning helps.

Instructions must be a single short line (`<=280` chars, no newlines) describing one atomic step—split
multi-step or multi-screen workflows into sequential `desktop_drive` calls:

* **Good (one concrete action per call):** `"Switch to the Reports tab"`, `"Click Settings"`,
  `"Type 'draft' into the Search box"`, `"Scroll down to the Billing section"`.
* **Bad (compound — split into sequential calls):** `"Open Settings, scroll to Billing, and click Export"`.

On a helper with UI Automation, every `desktop_drive` planner turn gets the foreground `window` and compact
`elements` beside the screenshot, and may use `click_element` and `wait_for`. A semantic step that fails
stops the rest of that turn's batch and tells the planner why; three failed turns in a row end the directive.
Each turn also lists the last 16 executed steps and notes in order as `completed_so_far`, so the planner does not
repeat them.
A turn's first `click_element` resolves against the controls already read for that turn while the frame is
unchanged and the list is complete, or truncated but the planner passed an explicit `index` or a name that
exactly equals one listed control's label (passive text may share it); later clicks, and any that do not
resolve, read the controls again.
Sub-goal planners are not offered `realtime_mode` or the other realtime motor tools.
A turn runs at most 8 desktop actions, enough to fill several visible form fields at once.
When the last turn ran no action and the screen has not changed since its controls were read, the result's
`window` and `elements` come from that reading; otherwise the screen settles and is read again.
The planner's `done` summary is returned to the caller and not drawn on screen, unless it used `overlay`;
instant shortcuts such as "next tab" still show "Done".

`POST .../desktop/drive` takes these options. Voice `/utterance` has none of them and plans from the
screenshot alone. The landing `window` and `elements` are read within `timeout_s`; they are left out after a
timeout or takeover, or when another directive has started.

| Field | HTTP default | MCP default | Effect |
| --- | --- | --- | --- |
| `max_turns` (1 to 40) | 40 | 12 | Caps planner turns; the planner is told how many remain. |
| `read_only` | false | false | Runs only clicks, scrolls, waits and navigation keys. |
| `skip_step_eval` | true | true | No separate completion check: the planner calls `done`. |
| `include_final_elements` | true | true | Adds `notes`, `window` and `elements` to the result. |
| `mid_batch_replan` | true | true | When the screen changes mid-batch, the decision model may drop the queued steps so the next turn replans. |

`read_only` refuses typing, held keys, key bursts, dragging, realtime mode and other keys such as `enter`,
`delete` or `ctrl+s`. It limits verbs, not targets: a click on a destructive control still runs, and only
the planner's instruction forbids it. Do not rely on it as a sandbox.
For pure-navigation `read_only=true` steps where the caller reads the returned `elements`, pass
`skip_step_eval=false` to enable fast `step_done` exit.

## Direct eyes and hands (`desktop_look`, `desktop_act`, `desktop_find`)

`desktop_look(include_image=false)` + `desktop_act` is the **primary fast path** for standard
UIA-backed desktop work: deterministic, token-lean control queries and batched actions without a
planner round-trip. A process holding the approved grant can inspect, search, and act directly. All
use the same exclusive grant check as `desktop_drive` (HTTP 403/409 for anyone else).

**`desktop_look(crop?, include_image?)`** is read-only: it works while the session is idle and never
changes who owns it. It waits for the latest helper frame (HTTP 504 if none has arrived) and returns
`session_id`, `width`, `height`, `seq`, `ts`, `status`, `active_overlay`, `held`, `user_clicks`,
`conversation`, plus:

* `crop_region` when `crop` (`{x, y, width, height}`, centred on `x, y` in full-screen pixels like the
  planner's zoom) was sent; an unusable crop is HTTP 422.
* `file`, a private line-scoped media reference to the JPEG (full or cropped), when the server has a
  media store and the grant belongs to a line. A grant stores at most 128 MiB of frames; past that the
  call is HTTP 409 and a fresh grant is needed.
* `image_b64`, the JPEG, unless `include_image` is false. REST always inlines it. A caller with a small
  reply budget may send `max_image_bytes`; MCP sends 1.3 MB because its client caps a response at 2 MiB, and a larger
  JPEG is replaced by `image_omitted` (use `crop` or fetch `file`).

**`desktop_act(actions, look_after?, include_image?, crop?, timeout_s?, guard_divergence?)`** runs 1 to 12 steps
(`{name, args}`; `timeout_s` above 0 up to 300, default 60). `guard_divergence` (default `true`) runs
mid-batch visual checks so an unexpected modal or major screen shift aborts the remaining queued steps
early and returns `status="diverged"`, `aborted_mid_batch=true`, and fresh landed controls; pass
`guard_divergence=false` to run without mid-batch visual checks. Names are the planner's tool names (`double`, `type`,
`press`, `hold`, `release` and `clear` are accepted for `double_click`, `type_text`, `press_key`, `hold_key`,
`release_key` and `clear_overlay`): `click_element`, `wait_for`, `click`, `double_click`, `move`, `drag`, `scroll`, `type_text`,
`press_key`, `hold_key`, `release_key`, `wait`, `key_burst`, `set_keys`, `move_relative`, `overlay`,
`clear_overlay`, `say`. Prefer `click_element` (`{name, role?, index?, exact?, button?, double?, crop?}`) over
raw `(x, y)` coordinates on dynamic pages and `wait_for` (`{text?, gone?, url_contains?, role?, timeout_ms?}`)
over blind `wait` chains. Optional `crop` (`{x, y, width, height}`, centred on `x, y`) crops the post-action look. Planner-only steps (`done`, `ask`, `zoom`, `note`, `realtime_mode`,
`exit_realtime_mode`) are refused.

* Every step is validated against the current frame **before any is sent**; the first bad one is
  HTTP 422 (`actions[i]: ...`) and the helper receives nothing.
* HTTP 409 while the session is stopped, busy with another directive, or taking audio.
* The batch is the session's one cancellable directive. A person's click or key, Escape, a voice stop or
  the caller disconnecting interrupts it, and the result is `ok: false` with `status` (`paused` or
  `aborted`), `paused_by_user`, `executed` and `user_clicks`.
* Keys still held when the batch ends, errors or is interrupted are released first, so a lone
  `hold_key` never ends the grant; `held` in the result is what remains.
* On success with `look_after` (default), the reply also carries the `desktop_look` fields,
  `screen_changed` (a newer frame arrived after the actions) and the new `image_b64`/`file`.
  If that look fails (for example the media cap) the reply keeps the result and adds `look_error`.

**`desktop_find(query, role?, exact?, crop?, limit?)`** searches visible accessibility controls by
text and optional role/crop without taking a screenshot or dumping every control, returning
`window`, `matches` (with exact `(cx, cy)` click coordinates), `total_matches`, and
`elements_truncated` (MCP passes `compact: true`). When `elements_truncated` is true and a target
control is missing from a `desktop_look`/`desktop_act` snapshot's `elements`, call
`desktop_find(query=...)` (searches up to 250 controls with zero image tokens) or
`desktop_look(include_image=false, max_elements=250)` before taking a cropped screenshot.

Over MCP the JPEG is returned as a native `image` content block next to the compact JSON text, never as
base64 inside the text or telemetry. MCP also applies a per-session response diet:

* **Click watermarking:** `user_clicks` events are tracked per `session_id` (bounded to recent
  sessions) so each human click is delivered once and omitted when unchanged.
* **Noise stripping:** successful non-paused `desktop_act` omits `executed`, and `file` is trimmed to
  `{"id": ...}`.
* **Smart image + UIA pairing:** explicitly passing `include_image: true` without explicit
  `include_elements: true` summarizes `elements` to high-signal items (`Document`, `[focused]`, and
  alert/dialog/error lines, capped at 10) with `elements_mode: "summary"`, leaving the diff baseline
  untouched.
* **UIA diffs:** on consecutive uncropped `desktop_act` calls within the same `(session_id, window
  title, Document URL)`, unchanged controls become `elements_unchanged: true` and small updates
  become `elements_diff: {added, removed}`. Navigation or `desktop_look` emits full controls and
  refreshes the baseline.

## Planner, decision, and voice models

GET and PUT `/api/settings/desktop-drive` select `planner_model`, `planner_base_url`,
`decision_model`, `decision_base_url`, `realtime_stt_model`, and `realtime_stt_base_url`.
Simple unambiguous commands (including single-word directional/control shortcuts `left`,
`right`, `up`, `down`, `enter`, `escape`, `backspace`, `undo`, `close window`, `scroll up`,
and `scroll down`) execute locally when exact-matched (questions ending in `?`, and replies
answering a pending `ask` prompt over text or voice, always route through the planner).
Other directives send the current JPEG, instruction, rolling per-session `conversation`
history, current `active_overlay` state, recent actions, and human input locations to the
selected planner. Batch speech transcription reuses Partyline's configured default
Voice / ASR preset (`Settings → Voice` via `shared_registry(db)`). Custom compatible
endpoints take an HTTP(S) (or WS(S) for realtime transcription) base URL and receive no
server credentials.

### Live streaming Realtime transcription (`realtime_stt_model`)
When `realtime_stt_model` is not `"off"` and its provider credentials/URL are configured,
`drive_start` advertises `live_audio: true` and `DriveSession` accepts continuous streaming
binary audio packets (`stream: true` on kind-2 `Audio` metadata).

* **OpenAI Realtime (`openai:gpt-4o-transcribe`, `openai:gpt-transcribe`, or custom `openai:*`):**
  connects to `wss://api.openai.com/v1/realtime?intent=transcription` with
  `Authorization: Bearer <OPENAI_API_KEY>`, sends GA `session.update` with
  `session.type: "transcription"`, `session.audio.input.format: {"type": "audio/pcm", "rate": 24000}`,
  `session.audio.input.transcription: {"model": model}`, and `server_vad`
  (`silence_duration_ms: 450`), resamples incoming 16 kHz PCM16 to 24 kHz mono PCM16 in
  pure Python, streams `input_audio_buffer.append`, broadcasts live partial words as
  `caption` on `drive_hud` and `desktop_status`, and dispatches finalized utterances on
  `conversation.item.input_audio_transcription.completed`.
* **Local / OpenAI-compatible Realtime (`openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b`
  defaulting to `http://127.0.0.1:8124`, or custom `openai-compatible:*`):** connects to
  `<ws_base>/v1/realtime` (never sends server OpenAI keys), waits for `session.created`,
  sends `{"type": "session.update", "model": model}` followed by an initial non-final
  `{"type": "input_audio_buffer.commit"}` to open streaming generation, streams native
  16 kHz mono PCM16 via `input_audio_buffer.append`, finalizes on speech pauses with
  `{"type": "input_audio_buffer.commit", "final": true}`, streams partial deltas as live
  captions, and emits finalized utterances on `done` / `transcription.done`.
* **On-demand local GPU supervision & live state:** for loopback (`127.0.0.1` / `::1`)
  `openai-compatible:` endpoints, `LocalRealtimeSupervisor` first probes whether a
  user-managed server is already listening; if not and a launcher is configured
  (`PARTYLINE_REALTIME_STT_LAUNCHERS` JSON map, `PARTYLINE_NEMOTRON_REALTIME_CMD`,
  or executable `/mnt/ai/run-nemotron-realtime.sh`), it spawns the server on demand (showing
  `"Loading speech model…"`), tracks active session leases, unloads the managed process
  group after 30 s idle so 0 MB VRAM stays occupied when unused, and cleans up on server
  shutdown. Live model state (`not_loaded`, `loading`, `loaded`, `error`) is returned by
  `GET /api/settings/desktop-drive` and `GET /api/desktop/status` and broadcast over
  `desktop_status` WebSocket events with zero polling.
* **Speech mode (`realtime_stt_streaming`, default on):** Streaming sends live audio to the
  Realtime socket for captions. Turning it off tells the helper (`drive_start.live_audio=false`)
  to record until you stop talking (the helper's native pause detector) and upload one hands-free take; the server then
  transcribes it once, with the selected local `openai-compatible:` model (acquired on demand
  and released afterwards) or otherwise the Settings → Voice preset. A change applies when
  Desktop Drive reconnects; saving it mid-session closes the current audio stream.
* **Real-time motor model (`motor_model`, `motor_base_url`, default `same`):** optional faster
  model for real-time actions (`same`, fast cloud models, or a custom `openai-compatible:` endpoint
  with an HTTP(S) `motor_base_url`, which reports the same `not_loaded` / `loading` / `loaded` /
  `error` state). Saved legacy Qwen3-VL-4B motor settings migrate to `same` on load, and saved
  Voxtral speech settings migrate to `off`.
* Streaming realtime sockets close cleanly on session stop, hands-free toggle off
  (`cancel: true`), or disconnect.

### Continuous Hands-Free speech filtering (`is_for_me`)
Continuous Hands-Free utterances (live realtime transcripts, helper hands-free audio takes
with `hands_free: true`, and `/api/desktop/utterance?hands_free=true` audio uploads — never
explicit typed text or push-to-talk) first run `evaluate_addressed` against the configured
**Decision model** (`openai:gpt-6-luna` via `/v1/decisions`, `gemini:gemini-decision-2`/`1`
via `/v1beta/decisions`, structured third-party/local JSON, or offline `local` heuristics)
with the transcript, recent conversation, `awaiting_input` flag, and current screen. Side
chatter and self-talk (`is_for_me = false`) are silently ignored (clearing transient captions
with zero clicks, planner calls, chat entries, or errors); addressed commands (`true`) run
immediately.

### Floating desktop text overlays (`overlay` / `clear`)
Planners may emit `overlay {"text": "...", "x": 640, "y": 420, "color": "white", "size": "md", "theme": "dark"}`
(only `text` required; `x`/`y` clamped to frame bounds, `color` in safe palette or `#RRGGBB`,
`size` in `sm|md|lg|xl`, `theme` in `dark|light`, `text` non-empty up to 1,000 chars) or
`clear` (no arguments). Either verb alone completes a directive cleanly with zero pointer or
keyboard actions. `say` and `ask` automatically send `drive_overlay` (`action: "set"`) unless
the turn explicitly called `overlay` or `clear`. The current `active_overlay` is included in
subsequent planner prompts for follow-up edits, and disconnecting sends `drive_overlay`
(`action: "clear"`).

### Conversational replies, `ask`, and session transcript
Each `DriveSession` keeps a rolling in-memory transcript (up to 24 bounded `ChatEntry`
items; the latest 12 are included in `drive_hud` and `desktop_status` `active.messages`).
User text directives, transcribed voice instructions, assistant `say`/`done` replies
(deduplicated when `done` repeats the last `say`), `ask` questions, and credential-safe
failure explanations are recorded in order and rendered live in the browser bar.

* Planners may answer questions or explain blockers with zero pointer/keyboard actions
  using `say "text"`, `done "summary"`, or `ask "question"`.
* A `say`-only turn with zero actions completes cleanly with `ok: true` and the spoken
  reply as `summary`.
* `ask "question"` ends the directive with `ok: true`, `status: "needs_input"`,
  `needs_input: true`, and `summary: "question"`, setting the session phase to
  `needs_input` in `desktop_status` (and in `drive_hud` for helpers advertising
  `drive_needs_input`; older `drive`-only helpers receive `idle` with the question text
  so they stay compatible).
* Common failures (missing provider key, planner HTTP status, unavailable voice preset
  mapped to fixed safe reasons, empty speech, missing initial frame, unparseable output,
  or step limit) report actionable, credential-safe messages without exposing keys,
  headers, raw config values, audio, or raw screen data.

### Planner endpoints
* **OpenAI (`openai:*`):** streaming Responses API (`POST https://api.openai.com/v1/responses`)
  with `store: false`, `stream: true`, `max_output_tokens: 1024`, system/user `input_text`,
  and JPEG `input_image`.
* **Anthropic (`anthropic:*`):** streaming Messages API (`POST https://api.anthropic.com/v1/messages`).
* **Gemini (`gemini:*`):** streaming `streamGenerateContent?alt=sse`.
* **OpenRouter (`openrouter:*`):** streaming `/api/v1/chat/completions`.
* **OpenAI-compatible (`openai-compatible:*`):** streaming `<planner_base_url>/chat/completions`
  without server vendor keys.

### Decision model tier (`decision_model`)
Between executed actions when a fresh screenshot arrives — and before paying for an
additional planner turn — the drive loop queries the configured fast decision model with
bounded questions (`step_done` and, when queued actions remain, `replan`). High-confidence
`step_done` completes the directive immediately without another planner round-trip;
high-confidence `replan` drops stale queued commands and triggers a fresh planner turn.
If the decision backend is unavailable, times out (10 s limit), or errors, the loop falls
back cleanly to the planner without failing the directive.

* **OpenAI Decisions (`openai:gpt-6-luna`):** `POST https://api.openai.com/v1/decisions`
  using `OPENAI_API_KEY`, `predicate` (`probability`), `choice` (`choices` objects), and
  `score` (`levels`).
* **Gemini Decisions (`gemini:gemini-decision-2`, `gemini:gemini-decision-1`):**
  `POST https://generativelanguage.googleapis.com/v1beta/decisions` using
  `GEMINI_API_KEY` or `GOOGLE_API_KEY`, `noul` (`noul` probability + `confidence`),
  `choice` (`criteria` map), and `score` (`criteria` rubric list).
* **Third-party & local models (`anthropic:*`, `openrouter:*`, `openai-compatible:*` with
  `decision_base_url`, or custom `openai:*`/`gemini:*`):** concise JSON-object structured
  decision prompting without leaking server credentials to compatible endpoints.
* **Local (`local`):** zero-network offline heuristics — compares post-ACK frame
  divergence and action history to trigger conservative `replan` when the screen shifts
  significantly before queued pointer actions or repeats a no-op action, falling back to
  the planner when completion is inconclusive.

## Helper transport

Use the authenticated screen socket. JSON messages carry a `type` and the
`session_id` issued in `drive_start`. The HUD can initiate `drive_connect`
without an ID. Inputs, acknowledgements and binary packets must match the session
and socket. See `partyline/desktop_drive_protocol.py` for field names and bounds.

A binary message contains one kind byte, a four-byte unsigned big-endian metadata
length, that many bytes of UTF-8 JSON, then the payload. Kind 1 carries a JPEG
with increasing sequence number. Kind 2 carries chunks of one WAV or interleaved
little-endian signed PCM16 take. Push-to-talk and batch takes end with `final: true`.
The helper marks all hands-free packets with `hands_free: true`. Batch listening
requires `audio_cancel: true` in `drive_start`. With `live_audio: true` the helper
streams continuous 16 kHz mono PCM16 including silence, with `stream: true` and
`final: false`. An empty `cancel: true`, `final: false` packet discards a partial
batch take. Switching off listening in either mode also sets `stop_listening: true`
to cancel pending decisions. Live shutdown retains `stream: true`.
`drive_hud` carries partial `caption` text alongside `messages`, and `drive_overlay`
(`action: "set" | "clear"`) controls floating desktop text overlays.

| Command verb | Fields in the JSON `args` object |
| --- | --- |
| move, double | x, y |
| click | x, y, button |
| drag | x1, y1, x2, y2 |
| scroll | x, y, dx, dy (positive dy scrolls up) |
| type | text |
| press, hold, release | key (press accepts a plus-separated chord) |
| wait | ms |

One planner `type` action accepts up to 4,096 characters. The server sends at
most 250 characters per `drive_cmd`, each with a distinct `cmd_id` and an
eight-second acknowledgement deadline. It waits for a successful acknowledgement
and rechecks control before sending the next chunk.

Use zero-based JPEG pixels for commands and human input. The helper maps them to
the captured monitor. Missing x and y for instant click, double and scroll mean
the current pointer. Acknowledge each command with its `cmd_id` after execution.
Report only physical user activity as `drive_user_input`. On interruption cancel
local actions immediately. Acknowledge cleanup releases even when paused. The
server waits for those acknowledgements before starting another directive and
ends the session if cleanup fails. Release held keys on stop or socket loss.

`desktop_look` and `desktop_act` accept `include_elements` (default true) and
`max_elements` (1–250, default 120). When the helper supports Windows UI Automation,
the look includes `window`, `elements`, and `elements_truncated`; elements contain
visible control text and full-screen click coordinates `cx` and `cy`, clipped to the
visible viewport (or requested `crop`) so off-screen elements are excluded. If controls cannot be retrieved, `elements_error` describes
the problem and the screenshot remains available. Older helpers return the screenshot
without these fields. Set `include_elements` to false to skip the request.
MCP may return fewer controls to keep its response within the client size limit;
`elements_truncated` indicates that controls were omitted. For browsers (when a `Document`
is present), child-window dialogs come first, followed by page content, focused chrome
controls, the address bar, and a capped slice of remaining chrome; native apps use
breadth-first order. If `elements_truncated` is true and a target control is missing from
`elements`, call `desktop_find(query=...)` or `desktop_look(include_image=false, max_elements=250)`
before taking a cropped screenshot.
