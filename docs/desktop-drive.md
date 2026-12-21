# Desktop drive server contract

A paired helper opts in with `capabilities: ["drive"]` in its protocol 1 hello.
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
  After private approval, `desktop_drive(instruction, timeout_s?)` executes directly.
  Call `desktop_release()` when finished. These specialist MCP operations are also
  available through `extras`. Their HTTP equivalents are POSTs to
  `/api/conversations/{conv_id}/desktop/{request|drive|release}`.
* The person can POST a JSON object containing `text` or a raw audio body with
  its `audio/*` content type to `/api/desktop/utterance`. The browser supplies
  `?session_id=<grant>` for both forms. A stale grant returns HTTP 409.
  Disconnecting the request cancels the running directive. A click or key interrupts
  the current directive and transfers control to the person. The person can
  continue with the same frame and pointer history. Double Escape or
  `POST /api/desktop/disconnect` ends the session. The process must request
  fresh approval after the person disconnects.

The live bar’s **Hands-free** switch turns off chat Hands-Free in this tab.
Speech sends automatically after the configured pause. Hiding the bar or tab
stops the microphone and discards queued takes.

## Planner, decision, and voice models

GET and PUT `/api/settings/desktop-drive` select `planner_model`, `planner_base_url`,
`decision_model`, and `decision_base_url`. Simple unambiguous commands execute locally
(questions ending in `?`, and replies answering a pending `ask` prompt over text or voice,
always route through the planner). Other directives send the current
JPEG, instruction, rolling per-session `conversation` history, recent actions, and
human input locations to the selected planner. Speech transcription reuses Partyline's
configured default Voice / ASR preset (`Settings → Voice` via `shared_registry(db)`).
Custom compatible endpoints take an HTTP(S) API base URL and receive no server credentials.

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
little-endian signed PCM16 take. Set `final` on the last chunk. To discard a
partial take, send an empty audio packet with `cancel: true` and `final: false`.
The helper enables Hands-free only when `drive_start` advertises `audio_cancel: true`.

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
